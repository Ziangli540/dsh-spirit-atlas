import test from 'node:test';
import assert from 'node:assert/strict';
import { applyPayload, previewPayload, emptyDb, ENTITY_TYPES, PREDICATES } from '../src/store.js';
import { detectContract, assertPluginPayload } from '../src/contract.js';

const enginePayload = () => ({
  source_key: 'obdb',
  schema_version: 1,
  sources: [{ id: 'src:obdb', url: 'https://example.invalid/obdb', title: '上游快照', license: 'MIT' }],
  entities: [
    {
      id: 'obdb:001',
      type: 'facility',
      canonical_name: 'Synthetic Brewery',
      country_code: 'IE',
      names: [{ language: 'en', name: 'Synthetic Brewery', name_type: 'canonical', source_id: 'src:obdb' }],
      claims: [
        {
          id: 'claim:001:category',
          field: 'category',
          value: 'beer',
          unit: null,
          evidence: [{ source_id: 'src:obdb', locator: 'sample.csv#row0', excerpt: 'beer' }],
        },
      ],
      geometry: { type: 'Point', coordinates: [-8.5, 51.9], precision: 'address_approx', source_id: 'src:obdb' },
    },
  ],
});

const pluginPayload = () => ({
  sources: [{ source_id: 'src-demo', url: 'https://example.invalid/demo', title: '示例来源' }],
  entities: [
    { id: 'facility-demo', type: 'facility', canonical_name: '示例酒厂' },
    { id: 'product-demo', type: 'product', canonical_name: '示例酒款' },
  ],
  names: [{ entity_id: 'product-demo', language: 'zh', name: '示例酒款', name_type: 'canonical' }],
  claims: [{ claim_id: 'cl-demo-1', entity_id: 'product-demo', field: 'abv_percent', value: 43, unit: '% ABV', evidence_ids: ['ev-demo-1'] }],
  evidence: [{ evidence_id: 'ev-demo-1', claim_id: 'cl-demo-1', source_id: 'src-demo', locator: 'page:1', excerpt: '43%' }],
  relations: [{ relation_id: 'rel-demo', subject_id: 'product-demo', predicate: 'produced_at', object_id: 'facility-demo' }],
  geometries: [{ geometry_id: 'geom-demo', geojson: { type: 'Point', coordinates: [-8.5, 51.9] }, precision: 'address_approx', source_id: 'src-demo' }],
  place_links: [{ entity_id: 'facility-demo', geometry_id: 'geom-demo' }],
});

test('engine 形态被识别，预览不允许提交', () => {
  const payload = enginePayload();
  const contract = detectContract(payload);
  assert.equal(contract.format, 'engine');
  assert.ok(contract.engine_markers.length >= 3);
  assert.ok(contract.fatal.some((m) => m.includes('engine 形态')));

  const preview = previewPayload(emptyDb(), payload);
  assert.equal(preview.can_commit, false);
  assert.equal(preview.contract.format, 'engine');
  assert.equal(preview.incoming.claims, 0, 'engine 形态的断言在 plugin 契约下不可见——这正是要拦下来的原因');
});

test('engine 形态提交时直接抛错，不做静默降级', () => {
  assert.throws(() => applyPayload(emptyDb(), enginePayload(), { mode: 'import' }), /engine 形态/);
  assert.throws(() => assertPluginPayload(enginePayload()), (error) => {
    assert.equal(error.contract.format, 'engine');
    return true;
  });
});

test('plugin 形态通过契约校验并给出预期告警', () => {
  const contract = assertPluginPayload(pluginPayload());
  assert.equal(contract.format, 'plugin');
  assert.equal(contract.fatal.length, 0);
  assert.equal(contract.warnings.length, 0);

  const noEvidence = pluginPayload();
  noEvidence.evidence = [];
  noEvidence.claims[0].evidence_ids = [];
  const warned = detectContract(noEvidence);
  assert.equal(warned.fatal.length, 0);
  assert.ok(warned.warnings.some((w) => w.includes('没有 evidence')));
});

test('place_links 不再重复计入 geometries', () => {
  const { counts } = applyPayload(emptyDb(), pluginPayload(), { mode: 'import' });
  assert.equal(counts.geometries, 1);
  assert.equal(counts.place_links, 1);
  assert.equal(counts.claims, 1);
  assert.equal(counts.evidence, 1);
});

test('契约常量与 schemas 保持一致', () => {
  assert.deepEqual(ENTITY_TYPES, [
    'category', 'place', 'region', 'facility', 'brand', 'product', 'product_variant', 'concept',
  ]);
  assert.ok(PREDICATES.includes('produced_at'));
  assert.ok(PREDICATES.includes('protected_region'));
});

test('缺实体、越界类型、未知谓词、悬空来源都被拦下', () => {
  const missing = detectContract({ entities: [] });
  assert.ok(missing.fatal.some((m) => m.includes('没有 entities')));

  const badType = pluginPayload();
  badType.entities[0].type = 'brewery';
  assert.ok(detectContract(badType).fatal.some((m) => m.includes('type 不在契约内')));

  const badPredicate = pluginPayload();
  badPredicate.relations[0].predicate = 'brewed_by';
  assert.ok(detectContract(badPredicate).fatal.some((m) => m.includes('谓词不在契约内')));

  const dangling = pluginPayload();
  dangling.evidence[0].source_id = 'src-nowhere';
  assert.ok(detectContract(dangling).fatal.some((m) => m.includes('未登记来源')));
});
