/**
 * 纯库入口：不依赖 DSH 宿主，可在任何 Node.js ≥ 20 项目里直接使用。
 *
 *   import { AtlasStore, applyPayload, emptyDb, search, audit } from 'dsh-spirit-atlas/lib';
 *
 * 插件入口仍是包根的 index.js（导出 apply(ctx, config)），两者互不影响：
 * index.js 需要宿主提供 ctx.tools，lib.js 只做纯函数与本地存储。
 */
export {
  SCHEMA_VERSION,
  AtlasStore,
  applyPayload,
  previewPayload,
  linkEvidence,
  emptyDb,
  defaultRoot,
  resolveRoot,
  nextId,
  readJson,
  writeJson,
  writeText,
  ensureDir,
  sha256,
  nowIso,
} from './src/store.js';

export {
  CONTRACT_FORMATS,
  ENTITY_TYPES,
  PREDICATES,
  assertPluginPayload,
  detectContract,
} from './src/contract.js';

export {
  normalizeName,
  tokenize,
  buildSearchIndex,
  search,
  matchesFilters,
  claimsOf,
} from './src/search.js';

export * from './src/geo.js';
export * from './src/atlas.js';
