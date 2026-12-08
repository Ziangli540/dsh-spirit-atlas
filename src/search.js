/**
 * 检索：多语言名称归一（去变音符号、大小写、标点），中文按二元组切分，
 * 拉丁文按词切分，评分由精确匹配、前缀匹配与词元覆盖相加。
 */

export function normalizeName(input) {
  return String(input ?? '')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .replace(/[’'`"“”‘’()（）[\]{}.,;:!?/\\|·•\-–—_&]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

export function tokenize(input) {
  const text = normalizeName(input);
  const tokens = new Set();
  for (const word of text.split(' ')) {
    if (!word) continue;
    tokens.add(word);
    if (/[\u4e00-\u9fa5]/.test(word)) {
      const chars = [...word];
      for (let i = 0; i < chars.length - 1; i += 1) tokens.add(chars[i] + chars[i + 1]);
      for (const ch of chars) tokens.add(ch);
    }
  }
  return [...tokens];
}

export function buildSearchIndex(db) {
  const index = new Map();
  const entries = [];
  for (const entity of db.entities) {
    const names = db.names.filter((n) => n.entity_id === entity.id);
    const aliases = names.map((n) => n.name);
    const all = [entity.canonical_name, ...aliases].filter(Boolean);
    const record = { id: entity.id, type: entity.type, names: all, normalized: all.map(normalizeName) };
    entries.push(record);
    for (const token of new Set(all.flatMap((name) => tokenize(name)))) {
      if (!index.has(token)) index.set(token, new Set());
      index.get(token).add(entity.id);
    }
  }
  return { index, entries };
}

export function search(db, { query, types, filters, limit = 20 }) {
  const { index, entries } = buildSearchIndex(db);
  const needle = normalizeName(query);
  const scored = [];
  const allowedTypes = types?.length ? new Set(types) : null;

  for (const entry of entries) {
    if (allowedTypes && !allowedTypes.has(entry.type)) continue;
    const entity = db.entities.find((e) => e.id === entry.id);
    if (!matchesFilters(db, entity, filters)) continue;
    let score = 0;
    const reasons = [];
    const exact = entry.normalized.find((name) => name === needle);
    if (exact) {
      score += 100;
      reasons.push('exact_name');
    }
    const prefix = entry.normalized.find((name) => name.startsWith(needle) && name !== needle);
    if (prefix) {
      score += 60;
      reasons.push('prefix_name');
    }
    const queryTokens = tokenize(query);
    let hits = 0;
    for (const token of queryTokens) {
      if (index.get(token)?.has(entry.id)) hits += 1;
    }
    if (hits && !exact) {
      score += Math.round((hits / Math.max(queryTokens.length, 1)) * 40);
      reasons.push(`token_hits:${hits}`);
    }
    if (entry.normalized.some((name) => name.includes(needle))) score += 15;
    if (!score) continue;
    scored.push({
      id: entry.id,
      type: entry.type,
      canonical_name: entity?.canonical_name,
      aliases: entry.names.slice(1, 5),
      score,
      reasons,
      country_code: entity?.place?.country_code ?? null,
    });
  }
  scored.sort((a, b) => b.score - a.score || String(a.canonical_name).localeCompare(String(b.canonical_name)));
  return scored.slice(0, Math.min(Number(limit) || 20, 100));
}

function claimValue(db, entityId, field) {
  const claims = db.claims.filter((c) => c.entity_id === entityId && c.field === field);
  if (!claims.length) return undefined;
  return claims[0].value;
}

export function matchesFilters(db, entity, filters = {}) {
  if (!filters || typeof filters !== 'object') return true;
  for (const [field, expected] of Object.entries(filters)) {
    if (expected === null || expected === undefined || expected === '') continue;
    const value =
      field === 'type'
        ? entity.type
        : field === 'country_code'
          ? entity.place?.country_code ?? claimValue(db, entity.id, 'country_code')
          : field === 'category'
            ? claimsOf(db, entity.id, 'category').map((c) => c.value)
            : claimValue(db, entity.id, field);
    if (Array.isArray(value)) {
      const wanted = Array.isArray(expected) ? expected : [expected];
      if (!wanted.some((v) => value.includes(v))) return false;
    } else if (Array.isArray(expected)) {
      if (!expected.includes(value)) return false;
    } else if (value !== expected) {
      return false;
    }
  }
  return true;
}

export function claimsOf(db, entityId, field) {
  return db.claims.filter((c) => c.entity_id === entityId && (!field || c.field === field));
}
