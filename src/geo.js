/**
 * 空间计算：WGS84 坐标校验、包围盒、点在多边形内、球面距离、跨反经线处理、网格索引。
 * 全部为成熟算法的最小实现，不做投影与地图渲染。
 */

export function validateLonLat([lon, lat]) {
  const issues = [];
  if (!Number.isFinite(lon) || lon < -180 || lon > 180) issues.push(`经度越界: ${lon}`);
  if (!Number.isFinite(lat) || lat < -90 || lat > 90) issues.push(`纬度越界: ${lat}`);
  return issues;
}

export function haversineKm([lon1, lat1], [lon2, lat2]) {
  const R = 6371.0088;
  const toRad = (deg) => (deg * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.min(1, Math.sqrt(a)));
}

export function bboxOf(geojson) {
  const coords = [];
  const visit = (node) => {
    if (typeof node?.[0] === 'number' && typeof node?.[1] === 'number') coords.push(node);
    else if (Array.isArray(node)) node.forEach(visit);
  };
  visit(geojson?.coordinates);
  if (!coords.length) return null;
  const lons = coords.map((c) => c[0]);
  const lats = coords.map((c) => c[1]);
  return [Math.min(...lons), Math.min(...lats), Math.max(...lons), Math.max(...lats)];
}

export function bboxContains([w, s, e, n], [lon, lat]) {
  const inLon = w <= e ? lon >= w && lon <= e : lon >= w || lon <= e;
  return inLon && lat >= s && lat <= n;
}

export function bboxIntersects(a, b) {
  const split = (box) => (box[0] <= box[2] ? [box] : [[box[0], box[1], 180, box[3]], [-180, box[1], box[2], box[3]]]);
  return split(a).some((x) =>
    split(b).some((y) => !(x[2] < y[0] || x[0] > y[2] || x[3] < y[1] || x[1] > y[3])),
  );
}

export function pointInPolygon(point, ring) {
  const [x, y] = point;
  let inside = false;
  const n = ring.length;
  for (let i = 0, j = n - 1; i < n; j = i, i += 1) {
    const [xi, yi] = ring[i];
    const [xj, yj] = ring[j];
    if (yi > y !== yj > y) {
      const xCross = ((xj - xi) * (y - yi)) / (yj - yi) + xi;
      if (x < xCross) inside = !inside;
    }
  }
  return inside;
}

export function pointInGeometry(point, geojson) {
  if (!geojson) return false;
  if (geojson.type === 'Point') return haversineKm(point, geojson.coordinates) < 0.001;
  if (geojson.type === 'Polygon') {
    const [outer, ...holes] = geojson.coordinates;
    if (!pointInPolygon(point, outer)) return false;
    return !holes.some((hole) => pointInPolygon(point, hole));
  }
  if (geojson.type === 'MultiPolygon') {
    return geojson.coordinates.some((polygon) => pointInGeometry(point, { type: 'Polygon', coordinates: polygon }));
  }
  return false;
}

/** 经纬度对齐的网格索引；查询时按包围盒枚举命中格子。 */
export class GridIndex {
  constructor(cellSize = 1) {
    this.cellSize = cellSize;
    this.cells = new Map();
  }

  key(lonCell, latCell) {
    return `${lonCell}:${latCell}`;
  }

  insert(item, bbox) {
    const [w, s, e, n] = bbox;
    const x0 = Math.floor(w / this.cellSize);
    const x1 = Math.floor(e / this.cellSize);
    const y0 = Math.floor(s / this.cellSize);
    const y1 = Math.floor(n / this.cellSize);
    for (let x = x0; x <= x1; x += 1) {
      for (let y = y0; y <= y1; y += 1) {
        const key = this.key(x, y);
        if (!this.cells.has(key)) this.cells.set(key, []);
        const bucket = this.cells.get(key);
        if (!bucket.includes(item)) bucket.push(item);
      }
    }
  }

  query(bbox) {
    const [w, s, e, n] = bbox;
    const out = new Set();
    const x0 = Math.floor(w / this.cellSize);
    const x1 = Math.floor(e / this.cellSize);
    const y0 = Math.floor(s / this.cellSize);
    const y1 = Math.floor(n / this.cellSize);
    for (let x = x0; x <= x1; x += 1) {
      for (let y = y0; y <= y1; y += 1) {
        for (const item of this.cells.get(this.key(x, y)) || []) out.add(item);
      }
    }
    return [...out];
  }
}

export function normalizeBbox(input) {
  const values = Array.isArray(input) ? input.map(Number) : null;
  if (!values || values.length !== 4 || values.some((v) => !Number.isFinite(v))) {
    throw new Error('bbox 需要 [west, south, east, north] 四个数值');
  }
  const [w, s, e, n] = values;
  if (s > n) throw new Error('bbox 南纬不能大于北纬');
  if (s < -90 || n > 90) throw new Error('bbox 纬度必须在 -90..90');
  if (w < -180 || e > 180) throw new Error('bbox 经度必须在 -180..180');
  return [w, s, e, n];
}

export function centroidOf(geojson) {
  const box = bboxOf(geojson);
  if (!box) return null;
  return [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2];
}
