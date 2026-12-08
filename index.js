/**
 * SpiritAtlas｜世界酒谱 · DSH 宿主插件
 * 地图优先的酒类知识库：实体—断言—证据三层数据，空间与多语检索，比较与地域统计，可复现导入与合规导出。
 * 无模型、无网络时，本地数据库的全部只读能力照常工作。
 */
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { AtlasStore, resolveRoot, applyPayload, previewPayload, linkEvidence, nowIso, writeJson } from './src/store.js';
import { detectContract } from './src/contract.js';
import { search } from './src/search.js';
import {
  entityGet,
  relationsOf,
  spatialQuery,
  compareEntities,
  aggregate,
  evidenceGet,
  audit,
  toGeoJson,
  toCsv,
  wikiArticle,
} from './src/atlas.js';
import { writeText, ensureDir } from './src/store.js';

export const inject = ['tools'];

const seedFile = fileURLToPath(new URL('./data/seed/seed.json', import.meta.url));
const fixtureFile = fileURLToPath(new URL('./data/fixtures/fixture.json', import.meta.url));

const renderJson = (_args, value) => [{ type: 'text', text: JSON.stringify(value, null, 2) }];
const output = {
  schema: { type: 'object', additionalProperties: true, properties: {} },
  render: renderJson,
};

function store(config) {
  return new AtlasStore(resolveRoot(config));
}

function loadDb(config) {
  const db = store(config).load();
  if (!db.entities.length) {
    throw new Error('数据库为空：先执行 atlas_seed 载入随包种子数据，或 atlas_import 导入自有数据');
  }
  db.claims = linkEvidence(db);
  return db;
}

export function apply(ctx, config = {}) {
  ctx.tools.register({
    name: 'atlas_seed',
    description:
      '向空数据库载入随包种子数据（12 个国家的 12 款具体酒款及其产地、产区、来源）或合成测试夹具。已有数据不会被覆盖。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        dataset: { type: 'string', enum: ['seed', 'fixture'], description: 'seed 为公开官方资料种子，fixture 为合成夹具（仅测试）' },
        force: { type: 'boolean', description: '已有数据时是否重建数据库，默认不重建' },
      },
      required: ['dataset'],
    },
    output,
    async execute(args) {
      const s = store(config);
      const file = args.dataset === 'fixture' ? fixtureFile : seedFile;
      if (s.exists() && args.force !== true) {
        const db = s.load();
        return { seeded: false, reason: '数据库已存在，未覆盖', dataset_revision: db.dataset_revision, entities: db.entities.length };
      }
      if (args.force === true && s.exists()) fs.rmSync(s.dbFile, { force: true });
      const result = s.seedIfEmpty(file);
      const db = s.load();
      return {
        seeded: result.seeded,
        counts: result.counts,
        entities: db.entities.length,
        claims: db.claims.length,
        sources: db.sources.length,
        dataset_revision: db.dataset_revision,
        data_root: s.root,
      };
    },
  });

  ctx.tools.register({
    name: 'atlas_status',
    description: '报告数据库状态：数据版本、实体与断言计数、覆盖情况、数据根目录，以及尚未接入的外部能力。',
    parameters: { type: 'object', additionalProperties: false, properties: {} },
    output,
    async execute() {
      const s = store(config);
      if (!s.exists()) {
        return {
          data_root: s.root,
          database: 'empty',
          next: '执行 atlas_seed（dataset=seed）载入随包数据',
          capabilities: CAPABILITIES,
        };
      }
      const db = s.load();
      const report = audit(db);
      return {
        data_root: s.root,
        database: 'ready',
        dataset_revision: db.dataset_revision,
        updated_at: db.updated_at,
        coverage: report.coverage,
        issue_count: report.issue_count,
        capabilities: CAPABILITIES,
      };
    },
  });

  ctx.tools.register({
    name: 'atlas_search',
    description:
      '多语言检索实体：精确名、前缀、词元与中文二元组匹配，可按类型与字段过滤。返回评分与命中原因，分页返回。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        query: { type: 'string', description: '酒名、品牌、产区或地名，支持中英文与原语言别名' },
        types: { type: 'array', items: { type: 'string' }, description: '实体类型过滤' },
        filters: { type: 'object', description: '字段过滤，例如 country_code、category' },
        limit: { type: 'number' },
      },
      required: ['query'],
    },
    output,
    async execute(args) {
      const db = loadDb(config);
      const results = search(db, {
        query: args.query,
        types: args.types,
        filters: args.filters,
        limit: args.limit,
      });
      return {
        query: args.query,
        total: results.length,
        results,
        dataset_revision: db.dataset_revision,
        note: results.length ? '计数仅为本库收录' : '未命中：可尝试原语言名称或放宽过滤条件',
      };
    },
  });

  ctx.tools.register({
    name: 'atlas_entity',
    description:
      '读取实体档案：名称、断言（含证据定位与来源链接）、关系、几何与断言完整度。可选择只看部分字段或只看关系。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        entity_id: { type: 'string' },
        include_fields: { type: 'array', items: { type: 'string' } },
        relations_only: { type: 'boolean' },
        predicates: { type: 'array', items: { type: 'string' } },
      },
      required: ['entity_id'],
    },
    output,
    async execute(args) {
      const db = loadDb(config);
      if (args.relations_only) {
        return {
          entity_id: args.entity_id,
          relations: relationsOf(db, args.entity_id, args.predicates),
          dataset_revision: db.dataset_revision,
        };
      }
      return entityGet(db, args.entity_id, args.include_fields);
    },
  });

  ctx.tools.register({
    name: 'atlas_spatial',
    description:
      '视野查询：按包围盒或参照地点返回已收录实体，含精度等级与到参照点的距离。未知坐标不进入点位层，国家级记录不会被当成酒厂点位。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        bbox: { type: 'array', items: { type: 'number' }, description: '[west, south, east, north]' },
        place_id: { type: 'string', description: '以该地点的几何中心为参照计算距离' },
        filters: { type: 'object' },
        limit: { type: 'number' },
      },
    },
    output,
    async execute(args) {
      const db = loadDb(config);
      return spatialQuery(db, {
        bbox: args.bbox,
        placeId: args.place_id,
        filters: args.filters,
        limit: args.limit,
      });
    },
  });

  ctx.tools.register({
    name: 'atlas_compare',
    description: '比较 2–4 个实体的字段：并列各来源断言与证据，缺值保留为空，不生成主观评分或跨类别质量排名。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        entity_ids: { type: 'array', items: { type: 'string' } },
        fields: { type: 'array', items: { type: 'string' } },
      },
      required: ['entity_ids'],
    },
    output,
    async execute(args) {
      const db = loadDb(config);
      return compareEntities(db, args.entity_ids, args.fields);
    },
  });

  ctx.tools.register({
    name: 'atlas_aggregate',
    description:
      '确定性统计：按国家、类型、类别或产区分组计数，给出分母、口径、更新时间与证据覆盖率。不使用本库占比冒称全球产量或市场份额。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        group_by: { type: 'string', enum: ['country_code', 'type', 'category', 'region'] },
        filters: { type: 'object' },
        metric: { type: 'string' },
      },
    },
    output,
    async execute(args) {
      const db = loadDb(config);
      return aggregate(db, {
        groupBy: args.group_by || 'country_code',
        filters: args.filters,
        metric: args.metric || 'count',
      });
    },
  });

  ctx.tools.register({
    name: 'atlas_evidence',
    description: '读取断言的证据链：来源 URL、许可、取得时间、定位与审核状态；未解析引用单独计数，不伪造替代引用。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        claim_ids: { type: 'array', items: { type: 'string' } },
        source_ids: { type: 'array', items: { type: 'string' } },
        entity_id: { type: 'string' },
      },
    },
    output,
    async execute(args) {
      const db = loadDb(config);
      return evidenceGet(db, {
        claimIds: args.claim_ids || [],
        sourceIds: args.source_ids || [],
        entityId: args.entity_id || null,
      });
    },
  });

  ctx.tools.register({
    name: 'atlas_import',
    description:
      '导入数据：先 preview 出新增、重复与冲突，再按 expected_revision 提交。提交是整批事务，校验失败不落盘；重复导入幂等。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        action: { type: 'string', enum: ['preview', 'commit'] },
        payload: {
          type: 'object',
          description:
            'plugin 形态的结构化数据：sources/entities/names/claims/evidence/geometries/relations/place_links 八个顶层数组。' +
            'engine 形态（实体内嵌 claims/evidence/geometry）会被拒绝，先用 tools/atlas_ingest.py --target plugin 转换。',
        },
        payload_path: { type: 'string', description: '本地 JSON 文件路径' },
        expected_revision: { type: 'number', description: '提交时要求与当前数据版本一致' },
        init: { type: 'boolean', description: '数据库为空时是否用该载荷初始化' },
      },
      required: ['action'],
    },
    output,
    async execute(args) {
      const s = store(config);
      let payload = args.payload;
      if (!payload && args.payload_path) {
        const file = path.resolve(args.payload_path);
        if (!fs.existsSync(file)) throw new Error(`导入文件不存在: ${file}`);
        payload = JSON.parse(fs.readFileSync(file, 'utf8'));
      }
      if (!payload) throw new Error('需要 payload 或 payload_path');
      const db = s.exists() ? s.load() : { ...emptyLike(), dataset_revision: 0 };
      if (args.action === 'preview') {
        return { ...previewPayload(db, payload), dataset_revision: db.dataset_revision };
      }
      if (!s.exists() && args.init !== true) {
        throw new Error('数据库为空：commit 需要 init=true，或先 atlas_seed');
      }
      if (s.exists() && args.expected_revision !== undefined && Number(args.expected_revision) !== db.dataset_revision) {
        throw new Error(`版本冲突：当前 ${db.dataset_revision}，请求 ${args.expected_revision}，请重新 preview`);
      }
      const { db: next, counts } = applyPayload(db, payload, { mode: 'import' });
      const saved = s.save(next);
      const contract = detectContract(payload);
      const batch = {
        batch_id: `batch-${saved.dataset_revision}`,
        imported_at: nowIso(),
        contract: { format: contract.format, warnings: contract.warnings },
        counts,
        dataset_revision: saved.dataset_revision,
      };
      writeJson(path.join(s.root, 'audit', `${batch.batch_id}.json`), batch);
      return {
        committed: true,
        contract: batch.contract,
        counts,
        dataset_revision: saved.dataset_revision,
        batch,
      };
    },
  });

  ctx.tools.register({
    name: 'atlas_export',
    description: '导出数据：GeoJSON（点位与区域）、CSV（酒款字段）或 Markdown 知识文章。导出含数据版本与来源标识，不含密钥与素材图片。',
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        format: { type: 'string', enum: ['geojson', 'csv', 'wiki'] },
        entity_id: { type: 'string', description: 'format=wiki 时必填' },
        types: { type: 'array', items: { type: 'string' } },
      },
      required: ['format'],
    },
    output,
    async execute(args) {
      const db = loadDb(config);
      const s = store(config);
      ensureDir(path.join(s.root, 'exports'));
      const stamp = new Date().toISOString().replace(/[:.]/g, '-');
      if (args.format === 'geojson') {
        const fc = toGeoJson(db, { types: args.types });
        const file = path.join(s.root, 'exports', `atlas-${stamp}.geojson`);
        writeText(file, `${JSON.stringify(fc, null, 2)}\n`);
        return { file, features: fc.features.length, dataset_revision: db.dataset_revision };
      }
      if (args.format === 'csv') {
        const csv = toCsv(db);
        const file = path.join(s.root, 'exports', `atlas-${stamp}.csv`);
        writeText(file, `${csv}\n`);
        return { file, lines: csv.split('\n').length - 1, dataset_revision: db.dataset_revision };
      }
      if (!args.entity_id) throw new Error('format=wiki 需要 entity_id');
      const markdown = wikiArticle(db, args.entity_id);
      const slug = args.entity_id.replace(/[^a-z0-9-]/gi, '-');
      const file = path.join(s.root, 'wiki', `${slug}.md`);
      writeText(file, `${markdown}\n`);
      return { file, chars: markdown.length, dataset_revision: db.dataset_revision };
    },
  });

  ctx.tools.register({
    name: 'atlas_audit',
    description:
      '数据质量审计：重复实体、无证据断言、未解析证据引用、可疑酒精度、零坐标与越界几何、测试夹具混入，并给出覆盖统计。',
    parameters: { type: 'object', additionalProperties: false, properties: {} },
    output,
    async execute() {
      const db = loadDb(config);
      const report = audit(db);
      const s = store(config);
      writeJson(path.join(s.root, 'audit', `audit-${Date.now()}.json`), report);
      return report;
    },
  });
}

const CAPABILITIES = {
  offline_read_only: 'available（本地 JSON 库，无网络即可检索、比较、统计、导出）',
  spatial_query: 'available（内置网格索引、包围盒、点在多边形内、球面距离）',
  multilang_search: 'available（归一化 + 中文二元组 + 前缀与词元评分）',
  data_import: 'available（JSON 结构化导入，事务与版本校验）',
  wikidata_adapter: 'not_implemented（未接入 Wikidata 转储与 SPARQL）',
  eambrosia_adapter: 'not_implemented（未接入 eAmbrosia API）',
  maplibre_ui: 'not_implemented（Web 地图面板需要宿主插槽实测后接入）',
  tile_services: 'not_configured（默认不依赖任何外部瓦片服务）',
};

function emptyLike() {
  return {
    schema_version: 1,
    dataset_revision: 0,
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
