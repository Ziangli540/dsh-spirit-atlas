import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import * as lib from '../lib.js';

const exampleFile = fileURLToPath(new URL('../examples/payload.example.json', import.meta.url));

test('lib 入口一次导出全部数据层能力', () => {
  const expected = [
    'AtlasStore', 'applyPayload', 'previewPayload', 'linkEvidence', 'emptyDb',
    'search', 'claimsOf', 'normalizeName',
    'entityGet', 'spatialQuery', 'compareEntities', 'aggregate', 'evidenceGet',
    'audit', 'toGeoJson', 'toCsv', 'wikiArticle',
    'bboxOf', 'haversineKm', 'pointInPolygon', 'GridIndex', 'normalizeBbox',
    'detectContract', 'assertPluginPayload', 'ENTITY_TYPES', 'PREDICATES',
  ];
  for (const name of expected) {
    assert.ok(lib[name] !== undefined, `lib 缺少导出: ${name}`);
  }
  assert.equal(lib.CONTRACT_FORMATS.join(','), 'plugin,engine');
});

test('只靠 lib 就能完成导入、检索、审计、导出闭环', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'atlas-lib-'));
  const store = new lib.AtlasStore(root);
  assert.equal(store.exists(), false, '新目录应当是空库');

  const payload = JSON.parse(fs.readFileSync(exampleFile, 'utf8'));
  const preview = lib.previewPayload(lib.emptyDb(), payload);
  assert.equal(preview.can_commit, true);

  const { db } = lib.applyPayload(lib.emptyDb(), payload, { mode: 'import' });
  const saved = store.save(db);
  assert.equal(saved.dataset_revision, 2);

  const live = store.load();
  live.claims = lib.linkEvidence(live);
  assert.equal(live.entities.length, 2);
  assert.equal(live.claims.length, 2);
  assert.equal(live.geometries.length, 1);

  const hits = lib.search(live, { query: '示例单一麦芽' });
  assert.ok(Array.isArray(hits), 'search 返回数组');
  assert.equal(hits[0].canonical_name, '示例单一麦芽 12 年');

  const detail = lib.entityGet(live, 'product-example-12');
  assert.equal(detail.claim_status.with_evidence, 2);
  assert.ok(detail.geometry === null || detail.geometry === undefined);

  const near = lib.spatialQuery(live, { bbox: [-10, 50, -6, 54] });
  assert.equal(near.total, 1);

  assert.equal(lib.audit(live).issue_count, 0);
  assert.equal(lib.toGeoJson(live).features.length, 1);
  assert.ok(lib.wikiArticle(live, 'product-example-12').includes('示例单一麦芽'));
});

test('lib 与插件入口共用同一份契约常量', async () => {
  const store = await import('../src/store.js');
  assert.deepEqual(lib.ENTITY_TYPES, store.ENTITY_TYPES);
  assert.deepEqual(lib.PREDICATES, store.PREDICATES);
});
