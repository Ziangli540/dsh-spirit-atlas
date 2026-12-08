/**
 * SpiritAtlas 数据层：实体、名称、断言、证据、来源、关系、几何。
 * 一次写入一个原子文件；每次发布递增 dataset_revision；断言只追加，冲突并列保留。
 */
import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import crypto from 'node:crypto';
import { ENTITY_TYPES, PREDICATES, assertPluginPayload, detectContract } from './contract.js';

export const SCHEMA_VERSION = 1;
export { ENTITY_TYPES, PREDICATES };

export function sha256(value) {
  return crypto.createHash('sha256').update(value).digest('hex');
}

export function nowIso() {
  return new Date().toISOString();
}

export function ensureDir(dir) {
  fs.mkdirSync(dir, { recursive: true });
  return dir;
}

export function readJson(file, fallback = null) {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch (error) {
    if (error.code === 'ENOENT') return fallback;
    throw new Error(`无法读取 ${file}: ${error.message}`);
  }
}

export function writeJson(file, value) {
  ensureDir(path.dirname(file));
  const tmp = `${file}.tmp-${process.pid}-${Date.now()}`;
  fs.writeFileSync(tmp, `${JSON.stringify(value, null, 2)}\n`, 'utf8');
  fs.renameSync(tmp, file);
  return file;
}

export function writeText(file, text) {
  ensureDir(path.dirname(file));
  const tmp = `${file}.tmp-${process.pid}-${Date.now()}`;
  fs.writeFileSync(tmp, text, 'utf8');
  fs.renameSync(tmp, file);
  return file;
}

export function defaultRoot() {
  return path.join(os.homedir(), 'DSH-Workbenches', 'spirit-atlas');
}

export function resolveRoot(config) {
  const configured = typeof config?.dataRoot === 'string' ? config.dataRoot.trim() : '';
  return configured ? path.resolve(configured) : defaultRoot();
}

export function emptyDb() {
  return {
    schema_version: SCHEMA_VERSION,
    dataset_revision: 1,
    updated_at: nowIso(),
    entities: [],
    names: [],
    claims: [],
    evidence: [],
    sources: [],
    relations: [],
    geometries: [],
    batches: [],
  };
}

export class AtlasStore {
  constructor(root) {
    this.root = ensureDir(path.resolve(root));
    ensureDir(path.join(this.root, 'wiki'));
    ensureDir(path.join(this.root, 'exports'));
    ensureDir(path.join(this.root, 'audit'));
  }

  get dbFile() {
    return path.join(this.root, 'atlas.json');
  }

  exists() {
    return fs.existsSync(this.dbFile);
  }

  load() {
    return readJson(this.dbFile, emptyDb());
  }

  save(db) {
    const next = { ...db, schema_version: SCHEMA_VERSION, updated_at: nowIso(), dataset_revision: Number(db.dataset_revision || 1) + 1 };
    writeJson(this.dbFile, next);
    return next;
  }

  /** 空库时载入随包种子数据；已有数据不覆盖。 */
  seedIfEmpty(seedFile) {
    if (this.exists()) return { seeded: false, reason: '数据库已存在' };
    const payload = readJson(seedFile);
    if (!payload) throw new Error(`种子文件不存在: ${seedFile}`);
    const db = emptyDb();
    const applied = applyPayload(db, payload, { mode: 'seed' });
    this.save(applied.db);
    return { seeded: true, counts: applied.counts, sources: payload.sources?.length ?? 0 };
  }

  wikiFile(slug) {
    const target = path.resolve(path.join(this.root, 'wiki'), slug.endsWith('.md') ? slug : `${slug}.md`);
    if (!target.startsWith(path.join(this.root, 'wiki'))) throw new Error('页面路径越界');
    return target;
  }
}

export function nextId(db, prefix, key) {
  const base = `${prefix}-${sha256(String(key)).slice(0, 10)}`;
  let id = base;
  const taken = new Set([
    ...db.entities.map((e) => e.id),
    ...db.claims.map((c) => c.claim_id),
    ...db.sources.map((s) => s.source_id),
    ...db.evidence.map((e) => e.evidence_id),
    ...db.relations.map((r) => r.relation_id),
    ...db.geometries.map((g) => g.geometry_id),
  ]);
  let n = 1;
  while (taken.has(id)) {
    n += 1;
    id = `${base}-${n}`;
  }
  return id;
}

function assertEntity(entity) {
  if (!entity || typeof entity !== 'object') throw new Error('实体必须是对象');
  if (!entity.id) throw new Error('实体缺少 id');
  if (!ENTITY_TYPES.includes(entity.type)) throw new Error(`未知实体类型: ${entity.type}`);
  if (!entity.canonical_name) throw new Error(`实体 ${entity.id} 缺少 canonical_name`);
}

/** 把一份结构化载荷合并进数据库，返回新库与统计；用于 seed 与 import。 */
export function applyPayload(db, payload, { mode = 'import' } = {}) {
  assertPluginPayload(payload);
  const next = {
    ...db,
    entities: [...db.entities],
    names: [...db.names],
    claims: [...db.claims],
    evidence: [...db.evidence],
    sources: [...db.sources],
    relations: [...db.relations],
    geometries: [...db.geometries],
  };
  for (const block of ['sources', 'entities', 'names', 'claims', 'evidence', 'geometries', 'relations']) {
    if (payload[block] && !Array.isArray(payload[block])) throw new Error(`${block} 必须是数组`);
  }
  const counts = { sources: 0, entities: 0, names: 0, claims: 0, evidence: 0, geometries: 0, place_links: 0, relations: 0, skipped: 0 };

  const pushUnique = (list, item, key) => {
    const exists = list.find((existing) => existing[key] === item[key]);
    if (exists) {
      counts.skipped += 1;
      return exists;
    }
    list.push(item);
    return item;
  };

  for (const source of payload.sources || []) {
    if (!source.source_id || !source.url) throw new Error('source 需要 source_id 与 url');
    pushUnique(next.sources, { retrieved_at: nowIso(), ...source }, 'source_id');
    counts.sources += 1;
  }

  for (const entity of payload.entities || []) {
    assertEntity(entity);
    const record = {
      status: 'provisional',
      created_at: nowIso(),
      updated_at: nowIso(),
      ...entity,
    };
    if (mode === 'import' && entity.is_test_fixture !== true) record.is_test_fixture = false;
    pushUnique(next.entities, record, 'id');
    counts.entities += 1;
  }

  const entityIds = new Set(next.entities.map((e) => e.id));

  for (const name of payload.names || []) {
    if (!entityIds.has(name.entity_id)) throw new Error(`名称指向不存在的实体: ${name.entity_id}`);
    const record = { language: 'und', name_type: 'canonical', ...name };
    const duplicate = next.names.some(
      (existing) =>
        existing.entity_id === record.entity_id &&
        existing.language === record.language &&
        existing.name === record.name,
    );
    if (duplicate) {
      counts.skipped += 1;
      continue;
    }
    next.names.push(record);
    counts.names += 1;
  }

  for (const geometry of payload.geometries || []) {
    if (!geometry.geometry_id || !geometry.geojson) throw new Error('geometry 需要 geometry_id 与 geojson');
    pushUnique(next.geometries, { crs: 'EPSG:4326', precision: 'unknown', ...geometry }, 'geometry_id');
    counts.geometries += 1;
  }
  const geometryIds = new Set(next.geometries.map((g) => g.geometry_id));
  const sourceIds = new Set(next.sources.map((s) => s.source_id));

  for (const link of payload.place_links || []) {
    const entity = next.entities.find((e) => e.id === link.entity_id);
    if (!entity) throw new Error(`几何链接指向不存在的实体: ${link.entity_id}`);
    if (!geometryIds.has(link.geometry_id)) throw new Error(`几何链接指向不存在的几何: ${link.geometry_id}`);
    const bucket = entity.type === 'region' ? 'region' : 'place';
    entity[bucket] = { ...(entity[bucket] || {}), geometry_id: link.geometry_id };
    counts.place_links += 1;
  }

  for (const claim of payload.claims || []) {
    if (!entityIds.has(claim.entity_id)) throw new Error(`断言指向不存在的实体: ${claim.entity_id}`);
    const record = {
      claim_id: claim.claim_id || nextId(next, 'claim', `${claim.entity_id}|${claim.field}|${JSON.stringify(claim.value)}`),
      status: 'verified',
      valid_from: null,
      valid_to: null,
      evidence_ids: [],
      ...claim,
    };
    if (record.geometry_id && !geometryIds.has(record.geometry_id)) {
      throw new Error(`断言 ${record.claim_id} 引用了不存在的几何 ${record.geometry_id}`);
    }
    pushUnique(next.claims, record, 'claim_id');
    counts.claims += 1;
  }
  const claimIds = new Set(next.claims.map((c) => c.claim_id));

  for (const evidence of payload.evidence || []) {
    if (!claimIds.has(evidence.claim_id)) throw new Error(`证据指向不存在的断言: ${evidence.claim_id}`);
    if (!sourceIds.has(evidence.source_id)) throw new Error(`证据指向不存在的来源: ${evidence.source_id}`);
    const record = {
      evidence_id: evidence.evidence_id || nextId(next, 'ev', `${evidence.claim_id}|${evidence.source_id}|${evidence.locator}`),
      review_status: 'pending',
      ...evidence,
    };
    pushUnique(next.evidence, record, 'evidence_id');
    counts.evidence += 1;
  }

  for (const relation of payload.relations || []) {
    if (!entityIds.has(relation.subject_id) || !entityIds.has(relation.object_id)) {
      throw new Error('关系两端必须是已登记实体');
    }
    if (!PREDICATES.includes(relation.predicate)) throw new Error(`未知谓词: ${relation.predicate}`);
    if (relation.claim_id && !claimIds.has(relation.claim_id)) {
      throw new Error(`关系引用了不存在的断言: ${relation.claim_id}`);
    }
    const record = {
      relation_id: relation.relation_id || nextId(next, 'rel', `${relation.subject_id}|${relation.predicate}|${relation.object_id}`),
      valid_from: null,
      valid_to: null,
      ...relation,
    };
    pushUnique(next.relations, record, 'relation_id');
    counts.relations += 1;
  }

  return { db: next, counts };
}

/** 把证据挂回断言，导入时保持引用一致：既包含证据自身的 claim 指向，也保留断言已声明的证据 ID。 */
export function linkEvidence(db) {
  const map = new Map();
  for (const evidence of db.evidence) {
    map.set(evidence.claim_id, [...(map.get(evidence.claim_id) || []), evidence.evidence_id]);
  }
  return db.claims.map((claim) => ({
    ...claim,
    evidence_ids: [...new Set([...(claim.evidence_ids || []), ...(map.get(claim.claim_id) || [])])],
  }));
}

export function previewPayload(db, payload) {
  const contract = detectContract(payload);
  const entityKeys = new Set(db.entities.map((e) => `${e.type}|${e.canonical_name.toLowerCase()}`));
  const incoming = payload.entities || [];
  const newEntities = incoming.filter((e) => !entityKeys.has(`${e.type}|${e.canonical_name.toLowerCase()}`));
  const duplicates = incoming.filter((e) => entityKeys.has(`${e.type}|${e.canonical_name.toLowerCase()}`));
  const claimKeys = new Set(db.claims.map((c) => `${c.entity_id}|${c.field}|${JSON.stringify(c.value)}`));
  const conflictClaims = (payload.claims || []).filter((c) => {
    const key = `${c.entity_id}|${c.field}|${JSON.stringify(c.value)}`;
    return claimKeys.has(key) === false && db.claims.some((x) => x.entity_id === c.entity_id && x.field === c.field);
  });
  const unknownSources = (payload.evidence || []).filter(
    (e) =>
      !db.sources.some((s) => s.source_id === e.source_id) &&
      !(payload.sources || []).some((s) => s.source_id === e.source_id),
  );
  return {
    contract: {
      format: contract.format,
      engine_markers: contract.engine_markers,
      fatal: contract.fatal,
      warnings: contract.warnings,
    },
    incoming: {
      entities: incoming.length,
      claims: (payload.claims || []).length,
      sources: (payload.sources || []).length,
      evidence: (payload.evidence || []).length,
      geometries: (payload.geometries || []).length,
      place_links: (payload.place_links || []).length,
    },
    new_entities: newEntities.map((e) => e.canonical_name),
    duplicate_entities: duplicates.map((e) => e.canonical_name),
    conflicting_claims: conflictClaims.slice(0, 20).map((c) => `${c.entity_id}:${c.field}`),
    evidence_without_source: unknownSources.length,
    can_commit: contract.fatal.length === 0 && unknownSources.length === 0,
  };
}
