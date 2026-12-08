import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { AtlasStore, applyPayload, previewPayload, linkEvidence, emptyDb } from '../src/store.js';
import { search, normalizeName, tokenize, claimsOf } from '../src/search.js';
import { bboxOf, haversineKm, pointInPolygon, GridIndex, normalizeBbox, validateLonLat } from '../src/geo.js';
import {
  entityGet,
  spatialQuery,
  compareEntities,
  aggregate,
  evidenceGet,
  audit,
  toGeoJson,
  toCsv,
  wikiArticle,
} from '../src/atlas.js';

const seedFile = fileURLToPath(new URL('../data/seed/seed.json', import.meta.url));
const fixtureFile = fileURLToPath(new URL('../data/fixtures/fixture.json', import.meta.url));

function seeded() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'atlas-test-'));
  const store = new AtlasStore(root);
  const result = store.seedIfEmpty(seedFile);
  assert.equal(result.seeded, true);
  const db = store.load();
  db.claims = linkEvidence(db);
  return { store, db };
}

test('种子数据载入并保持引用一致', () => {
  const { db } = seeded();
  assert.ok(db.entities.length >= 40);
  assert.ok(db.claims.length >= 36);
  assert.equal(db.sources.length, 12);
  const report = audit(db);
  assert.equal(report.issues.filter((i) => i.kind === 'unresolved_evidence_ref').length, 0);
  assert.equal(report.issues.filter((i) => i.kind === 'evidence_source_missing').length, 0);
  assert.equal(report.issues.filter((i) => i.kind === 'zero_coordinate').length, 0);
  assert.ok(report.coverage.countries >= 9);
  assert.ok(report.coverage.products >= 12);
});

test('重复载入不覆盖已有数据库', () => {
  const { store } = seeded();
  const again = store.seedIfEmpty(seedFile);
  assert.equal(again.seeded, false);
  assert.match(again.reason, /已存在/);
});

test('中文与英文检索都能命中同一酒款', () => {
  const { db } = seeded();
  const zh = search(db, { query: '拉弗格' });
  assert.ok(zh.some((r) => r.id === 'product-laphroaig-10'));
  const en = search(db, { query: 'laphroaig' });
  assert.ok(en.some((r) => r.id === 'product-laphroaig-10'));
  assert.ok(en.find((r) => r.id === 'product-laphroaig-10').reasons.includes('prefix_name'));
  const filtered = search(db, { query: 'whisky', types: ['category'] });
  assert.equal(filtered.length, 0);
  assert.equal(normalizeName('  Moët & Chandon  '), 'moet chandon');
  assert.ok(tokenize('飞天茅台').includes('飞天'));
});

test('实体详情包含证据定位与来源链接', () => {
  const { db } = seeded();
  const detail = entityGet(db, 'product-laphroaig-10');
  const abv = detail.claims.find((c) => c.field === 'abv_percent');
  assert.equal(abv.value, 40);
  assert.equal(abv.unit, '% ABV');
  assert.equal(abv.status, 'conflicting');
  assert.ok(abv.evidence[0].resolved);
  assert.match(abv.evidence[0].source_url, /^https:\/\//);
  assert.ok(detail.relations.some((r) => r.predicate === 'produced_at'));
  assert.equal(detail.claim_status.without_evidence, 0);
  assert.throws(() => entityGet(db, 'product-missing'));
});

test('视野查询只返回有几何的实体并标注精度', () => {
  const { db } = seeded();
  const near = spatialQuery(db, { bbox: [-7, 55, -5, 56] });
  assert.ok(near.results.some((r) => r.entity_id === 'facility-laphroaig'));
  assert.ok(near.points_shown >= 1);
  const ref = spatialQuery(db, { placeId: 'facility-guiness' });
  assert.ok(ref.results.length >= 1);
  assert.equal(ref.results[0].distance_km, 0);
  const none = spatialQuery(db, { bbox: [-170, -80, -160, -70] });
  assert.equal(none.total, 0);
  assert.throws(() => spatialQuery(db, { bbox: [1, 2, 3] }));
});

test('比较矩阵保留缺失与证据，不给综合评分', () => {
  const { db } = seeded();
  const result = compareEntities(db, ['product-laphroaig-10', 'product-guinness-draught'], ['abv_percent', 'age_statement_years']);
  assert.equal(result.entities.length, 2);
  const abvRow = result.rows.find((r) => r.field === 'abv_percent');
  assert.equal(abvRow.cells[0].value[0], 40);
  assert.equal(abvRow.cells[1].value[0], 4.2);
  const ageRow = result.rows.find((r) => r.field === 'age_statement_years');
  assert.equal(ageRow.cells[1].status, 'missing');
  assert.equal(ageRow.cells[1].value, null);
  assert.ok(result.missing_cells.length >= 1);
  assert.throws(() => compareEntities(db, ['product-laphroaig-10']));
});

test('地域统计给出分母与口径', () => {
  const { db } = seeded();
  const byCountry = aggregate(db, { groupBy: 'country_code' });
  assert.ok(byCountry.denominator >= 40);
  assert.ok(byCountry.rows.some((r) => r.key === 'GB'));
  assert.match(byCountry.note, /不代表全球产量/);
  const byType = aggregate(db, { groupBy: 'type' });
  assert.equal(byType.rows.reduce((a, b) => a + b.count, 0), byType.denominator);
  const byCategory = aggregate(db, { groupBy: 'category', filters: { type: 'product' } });
  assert.ok(byCategory.rows.length >= 5);
});

test('证据链可解析且未解析引用单独计数', () => {
  const { db } = seeded();
  const chain = evidenceGet(db, { claimIds: ['cl-laph-2'] });
  assert.equal(chain.claims, 1);
  assert.equal(chain.unresolved_evidence, 0);
  assert.equal(chain.items[0].evidence[0].source.license, 'official-site-terms');
  const bySource = evidenceGet(db, { sourceIds: ['src-jameson'] });
  assert.ok(bySource.claims >= 2);
});

test('导入预览与提交保持事务与版本一致', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'atlas-import-'));
  const store = new AtlasStore(root);
  const payload = {
    sources: [{ source_id: 'src-new', url: 'https://example.invalid/new', title: '新增来源' }],
    entities: [
      { id: 'product-new', type: 'product', canonical_name: 'Fixture 新酒款' },
      { id: 'facility-new', type: 'facility', canonical_name: 'Fixture 新酒厂' },
    ],
    claims: [
      { claim_id: 'cl-new-1', entity_id: 'product-new', field: 'abv_percent', value: 45, unit: '% ABV', evidence_ids: ['ev-new-1'] },
    ],
    evidence: [
      { evidence_id: 'ev-new-1', claim_id: 'cl-new-1', source_id: 'src-new', locator: 'page:1', excerpt: '45%' },
    ],
    relations: [
      { relation_id: 'rel-new', subject_id: 'product-new', predicate: 'produced_at', object_id: 'facility-new', claim_id: 'cl-new-1' },
    ],
  };
  const preview = previewPayload(emptyDb(), payload);
  assert.equal(preview.incoming.entities, 2);
  assert.equal(preview.can_commit, true);
  const { db: next, counts } = applyPayload(emptyDb(), payload, { mode: 'import' });
  assert.equal(counts.entities, 2);
  assert.equal(counts.claims, 1);
  const saved = store.save(next);
  assert.equal(saved.dataset_revision, 2);
  const again = applyPayload(saved, payload, { mode: 'import' });
  assert.equal(again.counts.skipped, 6);
  assert.equal(again.db.entities.length, 2);
  assert.throws(() =>
    applyPayload(emptyDb(), { evidence: [{ evidence_id: 'x', claim_id: 'nope', source_id: 'nope', locator: 'a' }] }),
  );
});

test('导出 GeoJSON、CSV 与知识文章', () => {
  const { db } = seeded();
  const fc = toGeoJson(db);
  assert.equal(fc.type, 'FeatureCollection');
  assert.equal(fc.features.length, 3);
  const csv = toCsv(db);
  assert.match(csv.split('\n')[0], /entity_id,name,type/);
  assert.ok(csv.split('\n').length >= 13);
  const article = wikiArticle(db, 'product-moet-brut-imperial');
  assert.match(article, /Moët & Chandon Brut Impérial/);
  assert.match(article, /\[\[ev:ev-moet-1\]\]/);
  assert.match(article, /protected_region/);
});

test('审计识别测试夹具与无证据断言', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'atlas-fixture-'));
  const store = new AtlasStore(root);
  store.seedIfEmpty(fixtureFile);
  const db = store.load();
  db.claims = linkEvidence(db);
  const report = audit(db);
  assert.ok(report.issues.some((i) => i.kind === 'fixture_in_dataset'));
  assert.ok(report.issues.some((i) => i.kind === 'claim_without_evidence'));
  assert.ok(report.issues.some((i) => i.kind === 'place_without_country'));
  assert.ok(report.coverage.entities >= 4);
});

test('几何工具处理边界与反经线', () => {
  assert.deepEqual(normalizeBbox([-10, -5, 10, 5]), [-10, -5, 10, 5]);
  assert.throws(() => normalizeBbox([1, 5, 6, 6, 2]));
  assert.deepEqual(validateLonLat([181, 0]).length, 1);
  const ring = [[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]];
  assert.equal(pointInPolygon([5, 5], ring), true);
  assert.equal(pointInPolygon([15, 5], ring), false);
  const box = bboxOf({ type: 'Polygon', coordinates: [ring] });
  assert.deepEqual(box, [0, 0, 10, 10]);
  const d = haversineKm([0, 0], [0, 1]);
  assert.ok(Math.abs(d - 111.2) < 0.5);
  const index = new GridIndex(5);
  index.insert('a', [9, 44, 11, 46]);
  assert.deepEqual(index.query([9.5, 44.5, 10, 45]), ['a']);
  assert.equal(claimsOf({ claims: [] }, 'x').length, 0);
});
