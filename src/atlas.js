/**
 * 查询与统计层：实体详情、关系、视野查询、比较、聚合、证据、审计、导出与知识文章编译。
 * 统计一律给出分母、口径、数据版本；缺值不补零，未知坐标不转成 0,0。
 */
import { bboxOf, bboxContains, GridIndex, normalizeBbox, haversineKm, pointInGeometry, centroidOf } from './geo.js';
import { claimsOf } from './search.js';
import { nowIso } from './store.js';

export function entityGet(db, entityId, includeFields) {
  const entity = db.entities.find((e) => e.id === entityId);
  if (!entity) throw new Error(`实体不存在: ${entityId}`);
  const claims = claimsOf(db, entityId).map((claim) => ({
    ...claim,
    evidence: (claim.evidence_ids || []).map((id) => {
      const evidence = db.evidence.find((x) => x.evidence_id === id);
      const source = evidence ? db.sources.find((s) => s.source_id === evidence.source_id) : null;
      return {
        evidence_id: id,
        resolved: Boolean(evidence),
        locator: evidence?.locator ?? null,
        excerpt: evidence?.excerpt ?? null,
        source_title: source?.title ?? null,
        source_url: source?.url ?? null,
        license: source?.license ?? null,
      };
    }),
  }));
  const filtered = includeFields?.length ? claims.filter((c) => includeFields.includes(c.field)) : claims;
  const relations = db.relations
    .filter((r) => r.subject_id === entityId || r.object_id === entityId)
    .map((r) => ({
      ...r,
      direction: r.subject_id === entityId ? 'out' : 'in',
      other_id: r.subject_id === entityId ? r.object_id : r.subject_id,
      other_name: db.entities.find((e) => e.id === (r.subject_id === entityId ? r.object_id : r.subject_id))?.canonical_name ?? null,
      claim: r.claim_id ? db.claims.find((c) => c.claim_id === r.claim_id) ?? null : null,
    }));
  const geometryId = entity.place?.geometry_id || entity.region?.geometry_id || null;
  const geometry = geometryId ? db.geometries.find((g) => g.geometry_id === geometryId) ?? null : null;
  const names = db.names.filter((n) => n.entity_id === entityId);
  return {
    entity,
    names,
    claims: filtered,
    relations,
    geometry,
    claim_status: summarizeClaims(filtered),
    dataset_revision: db.dataset_revision,
  };
}

export function summarizeClaims(claims) {
  const withEvidence = claims.filter((c) => (c.evidence_ids || []).length > 0).length;
  return {
    total: claims.length,
    with_evidence: withEvidence,
    without_evidence: claims.length - withEvidence,
    statuses: claims.reduce((acc, c) => {
      acc[c.status] = (acc[c.status] || 0) + 1;
      return acc;
    }, {}),
  };
}

export function relationsOf(db, entityId, predicates) {
  const entity = db.entities.find((e) => e.id === entityId);
  if (!entity) throw new Error(`实体不存在: ${entityId}`);
  const wanted = predicates?.length ? new Set(predicates) : null;
  return db.relations
    .filter((r) => (r.subject_id === entityId || r.object_id === entityId) && (!wanted || wanted.has(r.predicate)))
    .map((r) => ({
      ...r,
      other_id: r.subject_id === entityId ? r.object_id : r.subject_id,
      other_name: db.entities.find((e) => e.id === (r.subject_id === entityId ? r.object_id : r.subject_id))?.canonical_name ?? null,
    }));
}

function spatialFeatures(db) {
  const features = [];
  for (const geometry of db.geometries) {
    const box = bboxOf(geometry.geojson);
    const linked = db.entities.filter(
      (e) => e.place?.geometry_id === geometry.geometry_id || e.region?.geometry_id === geometry.geometry_id,
    );
    for (const entity of linked) {
      features.push({
        entity_id: entity.id,
        name: entity.canonical_name,
        type: entity.type,
        accuracy_level: entity.place?.accuracy_level ?? geometry.precision ?? 'unknown',
        geometry_id: geometry.geometry_id,
        bbox: box,
        geojson: geometry.geojson,
        source_id: geometry.source_id ?? null,
        precision: geometry.precision,
      });
    }
  }
  return features;
}

export function spatialQuery(db, { bbox, placeId, filters = {}, limit = 100 }) {
  const features = spatialFeatures(db);
  const index = new GridIndex(1);
  for (const feature of features) if (feature.bbox) index.insert(feature.entity_id, feature.bbox);
  const box = bbox ? normalizeBbox(bbox) : null;
  let center = null;
  if (placeId) {
    const placeGeometry = db.geometries.find(
      (g) => db.entities.find((e) => e.id === placeId && (e.place?.geometry_id === g.geometry_id || e.region?.geometry_id === g.geometry_id)),
    );
    if (!placeGeometry) throw new Error(`地点没有可用几何: ${placeId}`);
    center = centroidOf(placeGeometry.geojson);
  }
  const candidates = box ? new Set(index.query(box)) : new Set(features.map((f) => f.entity_id));
  const results = features
    .filter((feature) => candidates.has(feature.entity_id))
    .filter((feature) => {
      const entity = db.entities.find((e) => e.id === feature.entity_id);
      if (filters.country_code && entity?.place?.country_code !== filters.country_code) return false;
      if (filters.type && entity?.type !== filters.type) return false;
      if (filters.category) {
        const categories = claimsOf(db, feature.entity_id, 'category').map((c) => c.value);
        if (!categories.includes(filters.category)) return false;
      }
      return true;
    })
    .map((feature) => ({
      ...feature,
      distance_km: center && feature.bbox ? Number(haversineKm(center, centroidOf(feature.geojson)).toFixed(2)) : null,
    }))
    .sort((a, b) => (a.distance_km ?? Infinity) - (b.distance_km ?? Infinity) || String(a.name).localeCompare(String(b.name)));

  return {
    bbox: box,
    place_id: placeId ?? null,
    total: results.length,
    points_shown: results.filter(
      (r) => r.geojson?.type === 'Point' && r.accuracy_level !== 'unknown',
    ).length,
    results: results.slice(0, Math.min(Number(limit) || 100, 500)),
    dataset_revision: db.dataset_revision,
    note: '计数只代表本库收录，不代表全球产量或行业规模',
  };
}

export function compareEntities(db, entityIds, fields) {
  if (!Array.isArray(entityIds) || entityIds.length < 2 || entityIds.length > 4) {
    throw new Error('比较需要 2–4 个实体');
  }
  const entities = entityIds.map((id) => {
    const entity = db.entities.find((e) => e.id === id);
    if (!entity) throw new Error(`实体不存在: ${id}`);
    return entity;
  });
  const fieldSet = fields?.length
    ? fields
    : [...new Set(entities.flatMap((e) => claimsOf(db, e.id).map((c) => c.field)))];
  const rows = fieldSet.map((field) => ({
    field,
    cells: entities.map((entity) => {
      const claims = claimsOf(db, entity.id, field);
      if (!claims.length) return { entity_id: entity.id, value: null, status: 'missing', evidence: [] };
      return {
        entity_id: entity.id,
        value: claims.map((c) => c.value),
        unit: claims[0].unit ?? null,
        claim_status: claims.map((c) => c.status),
        status: claims.some((c) => c.status === 'conflicting')
          ? 'conflicting'
          : claims.some((c) => (c.evidence_ids || []).length)
            ? 'sourced'
            : 'unsourced',
        evidence: claims.flatMap((c) =>
          (c.evidence_ids || []).map((id) => {
            const evidence = db.evidence.find((x) => x.evidence_id === id);
            return { evidence_id: id, resolved: Boolean(evidence), locator: evidence?.locator ?? null };
          }),
        ),
      };
    }),
  }));
  return {
    entities: entities.map((e) => ({ id: e.id, name: e.canonical_name, type: e.type })),
    rows,
    missing_cells: rows.flatMap((row) => row.cells.filter((c) => c.status === 'missing').map((c) => `${row.field}:${c.entity_id}`)),
    dataset_revision: db.dataset_revision,
  };
}

export function aggregate(db, { groupBy = 'country_code', filters = {}, metric = 'count' }) {
  const entities = db.entities.filter((entity) => {
    if (filters.type && entity.type !== filters.type) return false;
    if (filters.country_code && entity.place?.country_code !== filters.country_code) return false;
    return true;
  });
  const groups = new Map();
  for (const entity of entities) {
    let key;
    if (groupBy === 'country_code') {
      const claim = claimsOf(db, entity.id, 'country_code')[0];
      key = entity.place?.country_code ?? claim?.value ?? '(未知国家)';
    } else if (groupBy === 'type') key = entity.type;
    else if (groupBy === 'category') {
      const categories = claimsOf(db, entity.id, 'category').map((c) => c.value);
      key = categories.length ? categories.join('/') : '(未分类)';
    } else if (groupBy === 'region') {
      const relation = db.relations.find((r) => r.subject_id === entity.id && r.predicate === 'produced_at');
      key = db.entities.find((e) => e.id === relation?.object_id)?.canonical_name ?? '(未关联产区)';
    } else {
      const claim = claimsOf(db, entity.id, groupBy)[0];
      key = claim?.value ?? '(缺失)';
    }
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(entity);
  }
  const total = entities.length;
  const rows = [...groups.entries()]
    .map(([key, list]) => {
      const claims = list.flatMap((entity) => claimsOf(db, entity.id));
      const withEvidence = claims.filter((c) => (c.evidence_ids || []).length).length;
      return {
        key,
        count: list.length,
        share: total ? Number((list.length / total).toFixed(4)) : 0,
        claims: claims.length,
        evidence_coverage: claims.length ? Number((withEvidence / claims.length).toFixed(4)) : 0,
        entity_ids: list.slice(0, 50).map((e) => e.id),
      };
    })
    .sort((a, b) => b.count - a.count || String(a.key).localeCompare(String(b.key)));

  return {
    metric: metric === 'count' ? 'count' : `${metric}（仅支持 count）`,
    group_by: groupBy,
    filters,
    denominator: total,
    denominator_label: '本库收录实体数',
    updated_at: db.updated_at,
    dataset_revision: db.dataset_revision,
    rows,
    note: '本表为本库统计，不代表全球产量、销量或市场份额',
  };
}

export function evidenceGet(db, { claimIds = [], sourceIds = [], entityId = null }) {
  let claims = db.claims;
  if (entityId) claims = claims.filter((c) => c.entity_id === entityId);
  if (claimIds.length) claims = claims.filter((c) => claimIds.includes(c.claim_id));
  if (sourceIds.length) {
    const allowed = new Set(
      db.evidence.filter((e) => sourceIds.includes(e.source_id)).map((e) => e.claim_id),
    );
    claims = claims.filter((c) => allowed.has(c.claim_id));
  }
  const items = claims.map((claim) => ({
    claim_id: claim.claim_id,
    entity_id: claim.entity_id,
    field: claim.field,
    value: claim.value,
    unit: claim.unit ?? null,
    status: claim.status,
    evidence: (claim.evidence_ids || []).map((id) => {
      const evidence = db.evidence.find((x) => x.evidence_id === id);
      const source = evidence ? db.sources.find((s) => s.source_id === evidence.source_id) : null;
      return {
        evidence_id: id,
        resolved: Boolean(evidence),
        locator: evidence?.locator ?? null,
        excerpt: evidence?.excerpt ?? null,
        review_status: evidence?.review_status ?? null,
        source: source
          ? {
              source_id: source.source_id,
              title: source.title,
              url: source.url,
              publisher: source.publisher ?? null,
              license: source.license ?? null,
              retrieved_at: source.retrieved_at,
            }
          : null,
      };
    }),
  }));
  const unresolved = items.reduce((acc, item) => acc + item.evidence.filter((e) => !e.resolved).length, 0);
  return { claims: items.length, unresolved_evidence: unresolved, items };
}

export function audit(db) {
  const issues = [];
  const byName = new Map();
  for (const entity of db.entities) {
    const key = `${entity.type}|${entity.canonical_name.toLowerCase()}`;
    if (byName.has(key)) {
      issues.push({ kind: 'duplicate_entity', a: byName.get(key), b: entity.id, name: entity.canonical_name });
    } else {
      byName.set(key, entity.id);
    }
    if (entity.is_test_fixture) {
      issues.push({ kind: 'fixture_in_dataset', entity_id: entity.id });
    }
    const located = db.relations.find((r) => r.subject_id === entity.id && r.predicate === 'located_in');
    const locatedCountry = located ? db.entities.find((e) => e.id === located.object_id)?.place?.country_code : null;
    const ownClaim = claimsOf(db, entity.id, 'country_code')[0]?.value ?? null;
    if (
      ['place', 'facility', 'region'].includes(entity.type) &&
      !entity.place?.country_code &&
      !entity.region?.country_code &&
      !locatedCountry &&
      !ownClaim
    ) {
      issues.push({ kind: 'place_without_country', entity_id: entity.id, type: entity.type });
    }
  }
  for (const claim of db.claims) {
    if (!(claim.evidence_ids || []).length) {
      issues.push({ kind: 'claim_without_evidence', claim_id: claim.claim_id, field: claim.field });
    }
    for (const id of claim.evidence_ids || []) {
      if (!db.evidence.some((e) => e.evidence_id === id)) {
        issues.push({ kind: 'unresolved_evidence_ref', claim_id: claim.claim_id, reference: id });
      }
    }
    if (claim.field === 'abv_percent') {
      const value = Number(claim.value);
      if (!Number.isFinite(value) || value <= 0 || value > 96) {
        issues.push({ kind: 'implausible_abv', claim_id: claim.claim_id, value: claim.value });
      }
      if (!claim.unit) issues.push({ kind: 'abv_without_unit', claim_id: claim.claim_id });
    }
  }
  for (const geometry of db.geometries) {
    const box = bboxOf(geometry.geojson);
    if (!box) {
      issues.push({ kind: 'empty_geometry', geometry_id: geometry.geometry_id });
      continue;
    }
    if (box[0] === 0 && box[1] === 0 && box[2] === 0 && box[3] === 0) {
      issues.push({ kind: 'zero_coordinate', geometry_id: geometry.geometry_id });
    }
    if (box[1] < -90 || box[3] > 90) {
      issues.push({ kind: 'latitude_out_of_range', geometry_id: geometry.geometry_id });
    }
  }
  for (const evidence of db.evidence) {
    if (!db.sources.some((s) => s.source_id === evidence.source_id)) {
      issues.push({ kind: 'evidence_source_missing', evidence_id: evidence.evidence_id });
    }
  }

  const countries = new Set([
    ...db.entities.map((e) => e.place?.country_code).filter(Boolean),
    ...db.claims.filter((c) => c.field === 'country_code').map((c) => String(c.value)),
  ]);
  const categories = new Set(db.claims.filter((c) => c.field === 'category').map((c) => c.value));
  const products = db.entities.filter((e) => e.type === 'product' || e.type === 'product_variant');
  const facilities = db.entities.filter((e) => e.type === 'facility');
  return {
    audited_at: nowIso(),
    dataset_revision: db.dataset_revision,
    issue_count: issues.length,
    issues: issues.slice(0, 200),
    coverage: {
      entities: db.entities.length,
      products: products.length,
      facilities: facilities.length,
      countries: countries.size,
      categories: categories.size,
      claims: db.claims.length,
      claims_with_evidence: db.claims.filter((c) => (c.evidence_ids || []).length).length,
      sources: db.sources.length,
    },
  };
}

export function toGeoJson(db, { types = ['facility', 'region', 'place'] } = {}) {
  const wanted = new Set(types);
  const features = [];
  for (const geometry of db.geometries) {
    for (const entity of db.entities) {
      if (!wanted.has(entity.type)) continue;
      const geometryId = entity.place?.geometry_id || entity.region?.geometry_id;
      if (geometryId !== geometry.geometry_id) continue;
      features.push({
        type: 'Feature',
        id: entity.id,
        geometry: geometry.geojson,
        properties: {
          entity_id: entity.id,
          name: entity.canonical_name,
          type: entity.type,
          accuracy_level: entity.place?.accuracy_level ?? geometry.precision ?? 'unknown',
          country_code: entity.place?.country_code ?? null,
          source_id: geometry.source_id ?? null,
        },
      });
    }
  }
  return {
    type: 'FeatureCollection',
    name: 'spirit-atlas',
    dataset_revision: db.dataset_revision,
    features,
  };
}

export function toCsv(db) {
  const header = ['entity_id', 'name', 'type', 'category', 'country_code', 'abv_percent', 'abv_unit', 'claims', 'with_evidence'];
  const lines = [header.join(',')];
  for (const entity of db.entities) {
    if (!['product', 'product_variant', 'brand'].includes(entity.type)) continue;
    const claims = claimsOf(db, entity.id);
    const category = claims.find((c) => c.field === 'category')?.value ?? '';
    const abv = claims.find((c) => c.field === 'abv_percent');
    const escape = (value) => {
      const text = value === null || value === undefined ? '' : String(value);
      return /[",\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
    };
    lines.push(
      [
        entity.id,
        escape(entity.canonical_name),
        entity.type,
        escape(category),
        entity.place?.country_code ?? '',
        abv?.value ?? '',
        abv?.unit ?? '',
        claims.length,
        claims.filter((c) => (c.evidence_ids || []).length).length,
      ].join(','),
    );
  }
  return lines.join('\n');
}

export function wikiArticle(db, entityId) {
  const detail = entityGet(db, entityId);
  const { entity } = detail;
  const lines = [
    `# ${entity.canonical_name}`,
    '',
    `- 实体标识：${entity.id}`,
    `- 类型：${entity.type}`,
    `- 数据版本：${db.dataset_revision}`,
    `- 编译时间：${nowIso()}`,
    '',
    '## 事实断言',
    '',
  ];
  if (!detail.claims.length) lines.push('（暂无断言）', '');
  for (const claim of detail.claims) {
    const unit = claim.unit ? ` ${claim.unit}` : '';
    const refs = claim.evidence
      .map((e) => (e.resolved ? `[[ev:${e.evidence_id}]]` : `[[未解析:${e.evidence_id}]]`))
      .join(' ');
    lines.push(`- ${claim.field}：${JSON.stringify(claim.value)}${unit}（${claim.status}）${refs ? ` ${refs}` : '（无证据）'}`);
  }
  lines.push('', '## 关系', '');
  for (const relation of detail.relations) {
    lines.push(`- ${relation.direction === 'out' ? `→ ${relation.predicate} ${relation.other_name}` : `← ${relation.predicate} ${relation.other_name}`}（${relation.relation_id}）`);
  }
  lines.push('', '## 证据来源', '');
  const seen = new Set();
  for (const claim of detail.claims) {
    for (const evidence of claim.evidence) {
      if (!evidence.resolved || seen.has(evidence.evidence_id)) continue;
      seen.add(evidence.evidence_id);
      lines.push(`- ${evidence.evidence_id}｜${evidence.locator}｜${evidence.source_title}｜${evidence.source_url}`);
    }
  }
  return lines.join('\n');
}
