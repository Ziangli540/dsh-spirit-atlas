/**
 * 数据契约识别与校验。
 *
 * 本仓库同时存在两种载荷形态：
 *   plugin   —— 本插件的数据契约：entities / names / claims / evidence / geometries / relations / place_links 八个顶层数组，全部扁平
 *   engine   —— 批处理取数脚本（tools/atlas_ingest.py）的输出：entities 内嵌 claims[].evidence[] 与 geometry，来源主键叫 id
 *
 * 两者都写着 schema_version: 1，但嵌套方式不同。engine 形态被当成 plugin 形态送进导入时，
 * 断言与证据会整块丢失而导入仍然成功，因此导入前必须显式识别并拒绝。
 */
export const ENTITY_TYPES = [
  'category', 'place', 'region', 'facility', 'brand', 'product', 'product_variant', 'concept',
];

export const PREDICATES = [
  'produced_at',
  'blended_at',
  'aged_at',
  'bottled_at',
  'ingredient_origin',
  'brand_origin',
  'headquarters_at',
  'located_in',
  'protected_region',
  'has_variant',
];

export const CONTRACT_FORMATS = ['plugin', 'engine'];

const ENGINE_MARKERS = [
  ['source_key', '顶层存在 source_key'],
  ['nested_claims', '实体内含 claims 数组'],
  ['nested_evidence', '实体内含 evidence 数组'],
  ['nested_geometry', '实体内含 geometry 对象'],
  ['source_id_key', '来源主键写作 id 而非 source_id'],
];

function looksLikeEngine(payload) {
  const hits = [];
  if (payload && Object.prototype.hasOwnProperty.call(payload, 'source_key')) hits.push('顶层存在 source_key');

  const sources = Array.isArray(payload?.sources) ? payload.sources : [];
  if (sources.some((s) => s && s.source_id === undefined && typeof s.id === 'string')) {
    hits.push('来源主键写作 id 而非 source_id');
  }

  const entities = Array.isArray(payload?.entities) ? payload.entities : [];
  if (entities.some((e) => Array.isArray(e?.claims) && e.claims.length > 0)) hits.push('实体内含 claims 数组');
  if (entities.some((e) => Array.isArray(e?.evidence) && e.evidence.length > 0)) hits.push('实体内含 evidence 数组');
  if (entities.some((e) => e?.geometry && typeof e.geometry === 'object' && !Array.isArray(e.geometry))) {
    hits.push('实体内含 geometry 对象');
  }

  return hits;
}

/**
 * 识别载荷形态。
 * 返回 { format, engine_markers, fatal, warnings }，fatal 非空时不得提交。
 */
export function detectContract(payload) {
  const fatal = [];
  const warnings = [];

  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
    return { format: 'unknown', engine_markers: [], fatal: ['载荷必须是 JSON 对象'], warnings };
  }

  const markers = looksLikeEngine(payload);
  if (markers.length > 0) {
    fatal.push(
      `载荷是 engine 形态（${markers.join('；')}），本插件的导入只接受 plugin 形态；` +
        '先执行 tools/atlas_ingest.py --target plugin 转换，否则断言与证据会整块丢失',
    );
    return { format: 'engine', engine_markers: markers, fatal, warnings };
  }

  if (payload.schema_version !== undefined && payload.schema_version !== 1) {
    fatal.push(`schema_version 只支持 1，收到 ${payload.schema_version}`);
  }

  for (const block of ['sources', 'entities', 'names', 'claims', 'evidence', 'geometries', 'relations', 'place_links']) {
    if (payload[block] !== undefined && !Array.isArray(payload[block])) fatal.push(`${block} 必须是数组`);
  }

  if (!Array.isArray(payload.entities) || payload.entities.length === 0) {
    fatal.push('载荷没有 entities，导入不会产生任何实体');
  }

  for (const entity of payload.entities || []) {
    if (!entity || typeof entity !== 'object') {
      fatal.push('entities 里存在非对象条目');
      continue;
    }
    if (!entity.id) fatal.push('实体缺少 id');
    if (!entity.type) fatal.push(`实体 ${entity.id} 缺少 type`);
    else if (!ENTITY_TYPES.includes(entity.type)) fatal.push(`实体 ${entity.id} 的 type 不在契约内: ${entity.type}`);
    if (!entity.canonical_name) fatal.push(`实体 ${entity.id} 缺少 canonical_name`);
  }

  for (const relation of payload.relations || []) {
    if (!PREDICATES.includes(relation?.predicate)) {
      fatal.push(`关系谓词不在契约内: ${relation?.predicate}`);
    }
  }

  const claimCount = Array.isArray(payload.claims) ? payload.claims.length : 0;
  if (claimCount === 0) {
    warnings.push('载荷没有 claims：导入后实体只有名称与几何，字段断言为空');
  }
  const evidenceCount = Array.isArray(payload.evidence) ? payload.evidence.length : 0;
  if (claimCount > 0 && evidenceCount === 0) {
    warnings.push('有 claims 但没有 evidence：导入后全部断言会记为无证据');
  }

  const sourceIds = new Set((payload.sources || []).map((s) => s?.source_id).filter(Boolean));
  for (const evidence of payload.evidence || []) {
    if (!sourceIds.has(evidence?.source_id)) {
      fatal.push(`证据 ${evidence?.evidence_id ?? '?'} 指向未登记来源: ${evidence?.source_id}`);
    }
  }

  return { format: 'plugin', engine_markers: [], fatal, warnings };
}

/** 提交前断言契约，engine 形态直接抛出，不做静默降级。 */
export function assertPluginPayload(payload) {
  const result = detectContract(payload);
  if (result.fatal.length > 0) {
    const error = new Error(`载荷不符合 plugin 契约：\n- ${result.fatal.join('\n- ')}`);
    error.contract = result;
    throw error;
  }
  return result;
}
