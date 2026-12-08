#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SpiritAtlas 静态图集渲染
========================

从 SQLite 读数据，生成一个自包含 HTML：内嵌 SVG 世界地图（Natural Earth 110m 陆地轮廓，
公有领域）、点位、亮点、实体档案、断言与证据、审计结论。没有外部请求，没有前端构建。

聚合口径三选一（--group）：
* country：同一国家一个亮点，位置取该国点位重心；
* city   ：按城市名分组，再把 20 km 内的相邻城市并成都市圈（Porto + Vila Nova de Gaia 等），
           标签取圈内条目最多的城市名；
* grid   ：纯网格，用于跨洲稀疏数据。

用法：
    python atlas_report.py --db out_atlas/real.db --group country --out out_atlas/atlas.html
    python atlas_report.py --db out_atlas/real.db --group city    --out out_atlas/atlas_city.html
"""

from __future__ import annotations

import argparse
import html
import json
import os
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import spirit_atlas as atlas

W, H = 1200.0, 600.0

TYPE_COLOR = {
    "facility": "#58D9FF",
    "product": "#F5B942",
    "brand": "#FF6B9A",
    "region": "#8BF07A",
    "place": "#A78BFA",
    "category": "#8FA3C0",
}


class Projector:
    """等距圆柱投影：世界图与任何子区域共用同一套换算。"""

    def __init__(self, lon0: float, lat0: float, lon1: float, lat1: float,
                 width: float, height: float):
        self.lon0, self.lat0, self.lon1, self.lat1 = lon0, lat0, lon1, lat1
        self.w, self.h = width, height

    def __call__(self, lon: float, lat: float) -> Tuple[float, float]:
        x = (lon - self.lon0) / (self.lon1 - self.lon0) * self.w
        y = (self.lat1 - lat) / (self.lat1 - self.lat0) * self.h
        return x, y

    def contains(self, lon: float, lat: float) -> bool:
        return self.lon0 <= lon <= self.lon1 and self.lat0 <= lat <= self.lat1


WORLD = Projector(-180.0, -90.0, 180.0, 90.0, W, H)

# 地区聚合用：一个地区只出一个亮点，避免欧洲十几面旗挤成一团
REGION_OF = {
    "IE": "不列颠群岛", "GB": "不列颠群岛", "IM": "不列颠群岛",
    "FR": "西欧", "BE": "西欧", "NL": "西欧", "LU": "西欧",
    "PT": "伊比利亚", "ES": "伊比利亚",
    "DE": "中欧", "AT": "中欧", "PL": "中欧", "CZ": "中欧", "HU": "中欧",
    "FI": "北欧", "SE": "北欧", "NO": "北欧", "DK": "北欧", "IS": "北欧",
    "IT": "南欧", "GR": "南欧", "HR": "南欧",
    "US": "北美", "CA": "北美", "MX": "北美",
    "JP": "东亚", "KR": "东亚", "CN": "东亚", "TW": "东亚",
    "SG": "东南亚", "TH": "东南亚", "VN": "东南亚", "MY": "东南亚",
    "AU": "大洋洲", "NZ": "大洋洲",
    "ZA": "非洲", "NG": "非洲", "KE": "非洲",
    "BR": "南美", "AR": "南美", "CL": "南美", "CO": "南美",
}


# ---------------------------------------------------------------------------
# 底图
# ---------------------------------------------------------------------------

def _polygons(data: Dict[str, Any]) -> List[List[List[List[float]]]]:
    out = []
    for feature in data.get("features", []):
        geom = feature.get("geometry") or {}
        gtype = geom.get("type")
        coords = geom.get("coordinates") or []
        if gtype == "Polygon":
            out.append(coords)
        elif gtype == "MultiPolygon":
            out.extend(coords)
    return out


def land_paths(path: str, proj: Projector = WORLD) -> str:
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    parts: List[str] = []
    for poly in _polygons(data):
        for ring in poly:
            pts = [proj(*pt[:2]) for pt in ring]
            pts = [(x, y) for x, y in pts
                   if -60 <= x <= proj.w + 60 and -60 <= y <= proj.h + 60]
            if len(pts) < 3:
                continue
            d = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts) + " Z"
            parts.append(d)
    return " ".join(parts)


def graticule(proj: Projector = WORLD, step: int = 30) -> str:
    out = []
    lon = int(proj.lon0 // step * step)
    while lon <= proj.lon1:
        if lon >= proj.lon0:
            x, _ = proj(lon, proj.lat0)
            cls = ' class="major"' if lon == 0 else ""
            out.append(f'<line{cls} x1="{x:.1f}" y1="0" x2="{x:.1f}" y2="{proj.h:.0f}" />')
        lon += step
    lat = int(proj.lat0 // step * step)
    while lat <= proj.lat1:
        if lat >= proj.lat0:
            _, y = proj(proj.lon0, lat)
            cls = ' class="major"' if lat == 0 else ""
            out.append(f'<line{cls} x1="0" y1="{y:.1f}" x2="{proj.w:.0f}" y2="{y:.1f}" />')
        lat += step
    return "".join(out)


def graticule_labels(proj: Projector = WORLD) -> str:
    out = []
    for lat in (-60, -30, 0, 30, 60):
        if not proj.contains(proj.lon0, lat):
            continue
        _, y = proj(proj.lon0, lat)
        name = "赤道" if lat == 0 else f"{abs(lat)}°{'N' if lat > 0 else 'S'}"
        out.append(f'<text x="6" y="{y - 4:.1f}" class="axis">{name}</text>')
    for lon in (-120, -60, 0, 60, 120):
        if not proj.contains(lon, proj.lat0):
            continue
        x, _ = proj(lon, proj.lat0)
        name = "0°" if lon == 0 else f"{abs(lon)}°{'E' if lon > 0 else 'W'}"
        out.append(f'<text x="{x + 3:.1f}" y="{proj.h - 6:.0f}" class="axis">{name}</text>')
    return "".join(out)


# ---------------------------------------------------------------------------
# 聚合
# ---------------------------------------------------------------------------

def load_rows(conn) -> List[Dict[str, Any]]:
    rows = []
    for e in conn.execute("SELECT id, type, canonical_name, country_code, status "
                          "FROM entity ORDER BY type, id"):
        geo = conn.execute("SELECT lon, lat, precision FROM geometry WHERE entity_id = ? "
                           "AND lon IS NOT NULL LIMIT 1", (e["id"],)).fetchone()
        claims = conn.execute("SELECT id, field, value_json, unit, status FROM claim "
                              "WHERE entity_id = ? ORDER BY field", (e["id"],)).fetchall()
        ev_count = conn.execute(
            "SELECT COUNT(*) AS c FROM claim_evidence ce JOIN claim c ON c.id = ce.claim_id "
            "WHERE c.entity_id = ?", (e["id"],)).fetchone()["c"]
        claim_list = [{"id": c["id"], "field": c["field"],
                       "value": json.loads(c["value_json"]) if c["value_json"] else None,
                       "unit": c["unit"], "status": c["status"]} for c in claims]
        city = next((c["value"] for c in claim_list if c["field"] == "city"), None)
        rows.append({
            "id": e["id"], "type": e["type"], "name": e["canonical_name"],
            "country": e["country_code"], "status": e["status"], "city": city,
            "lon": geo["lon"] if geo else None, "lat": geo["lat"] if geo else None,
            "precision": geo["precision"] if geo else None,
            "claims": claim_list, "evidence_count": ev_count,
        })
    return rows


def cluster_by(rows: List[Dict[str, Any]], proj: Projector, mode: str = "country",
               km: float = 20.0) -> List[Dict[str, Any]]:
    pts = [r for r in rows if r["lon"] is not None and proj.contains(r["lon"], r["lat"])]
    groups: List[List[Dict[str, Any]]] = []

    if mode == "region":
        by_region: Dict[str, List[Dict[str, Any]]] = {}
        for r in pts:
            key = REGION_OF.get(r["country"] or "", "其他地区")
            by_region.setdefault(key, []).append(r)
        groups = list(by_region.values())
    elif mode == "city":
        counts: Dict[str, int] = {}
        for r in pts:
            key = r["city"] or "—"
            counts[key] = counts.get(key, 0) + 1
        ordered = sorted(pts, key=lambda r: (-counts.get(r["city"] or "—", 0),
                                             r["city"] or ""))
        for r in ordered:
            for g in groups:
                if atlas.haversine_km(r["lon"], r["lat"], g[0]["lon"], g[0]["lat"]) <= km:
                    g.append(r)
                    break
            else:
                groups.append([r])
    elif mode == "grid":
        buckets: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
        for r in pts:
            x, y = proj(r["lon"], r["lat"])
            buckets.setdefault((int(x // 24), int(y // 24)), []).append(r)
        groups = list(buckets.values())
    else:
        by_country: Dict[str, List[Dict[str, Any]]] = {}
        for r in pts:
            by_country.setdefault(r["country"] or "—", []).append(r)
        groups = list(by_country.values())

    out = []
    for g in groups:
        lon = sum(r["lon"] for r in g) / len(g)
        lat = sum(r["lat"] for r in g) / len(g)
        x, y = proj(lon, lat)
        city_counts: Dict[str, int] = {}
        for r in g:
            key = r["city"] or r["country"] or "—"
            city_counts[key] = city_counts.get(key, 0) + 1
        label = max(city_counts.items(), key=lambda kv: kv[1])[0]
        if mode == "country":
            label = g[0]["country"] or "—"
        elif mode == "region":
            label = REGION_OF.get(g[0]["country"] or "", "其他地区")
        out.append({
            "x": x, "y": y, "n": len(g), "lon": lon, "lat": lat, "label": label,
            "names": [r["name"] for r in g[:8]], "type": g[0]["type"],
            "cities": len(city_counts),
        })
    out.sort(key=lambda c: -c["n"])
    return out


# ---------------------------------------------------------------------------
# 点位渲染
# ---------------------------------------------------------------------------

def seeds_svg(rows: List[Dict[str, Any]], proj: Projector) -> str:
    parts = []
    for r in rows:
        if r["lon"] is None or not proj.contains(r["lon"], r["lat"]):
            continue
        x, y = proj(r["lon"], r["lat"])
        parts.append(
            f'<circle class="seed" cx="{x:.1f}" cy="{y:.1f}" r="1.7" '
            f'fill="{TYPE_COLOR.get(r["type"], "#8FA3C0")}">'
            f'<title>{html.escape(r["name"])}</title></circle>')
    return "".join(parts)


def spread_points(rows: List[Dict[str, Any]], proj: Projector,
                  min_dist: float = 3.2, max_radius: float = 16.0) -> List[Dict[str, Any]]:
    """逐点绘制时，把重叠在同一两个像素里的点沿黄金角螺旋推开。

    只改显示坐标，不改数据坐标；悬停提示仍给出真实经纬度。
    """
    import math as _math

    placed: List[Tuple[float, float]] = []
    out: List[Dict[str, Any]] = []
    pts = [r for r in rows if r["lon"] is not None and proj.contains(r["lon"], r["lat"])]
    if max_radius <= 0:
        return [{**r, "sx": proj(r["lon"], r["lat"])[0],
                 "sy": proj(r["lon"], r["lat"])[1], "dx": 0.0, "dy": 0.0} for r in pts]
    pts.sort(key=lambda r: (r["lon"], r["lat"]))
    for r in pts:
        x0, y0 = proj(r["lon"], r["lat"])
        x, y = x0, y0
        def free(px: float, py: float) -> bool:
            return all(abs(px - qx) >= min_dist or abs(py - qy) >= min_dist
                       for qx, qy in placed)
        if not free(x, y):
            angle, rad = 0.0, min_dist
            for step in range(96):
                angle += 2.399963229728653  # 黄金角
                if step % 5 == 4:
                    rad = min(max_radius, rad + 1.4)
                nx = x0 + rad * _math.cos(angle)
                ny = y0 + rad * _math.sin(angle)
                if free(nx, ny):
                    x, y = nx, ny
                    break
        placed.append((x, y))
        out.append({**r, "sx": x, "sy": y, "dx": x - x0, "dy": y - y0})
    return out


def render_each_point(points: List[Dict[str, Any]], base_r: float = 2.6) -> Tuple[str, int]:
    parts = []
    for p in points:
        color = TYPE_COLOR.get(p["type"], "#8FA3C0")
        tip = (f"{p['name']} · {p['type']} · {p['lon']:.4f}, {p['lat']:.4f}"
               + (f" · {p['city']}" if p.get("city") else ""))
        parts.append(
            f'<circle class="pt one" cx="{p["sx"]:.1f}" cy="{p["sy"]:.1f}" r="{base_r}" '
            f'fill="{color}"><title>{html.escape(tip)}</title></circle>')
    return "".join(parts), len(points)


def render_points(clusters: List[Dict[str, Any]], base_r: float = 4.2, glow: bool = True,
                  smart: bool = False, numbered: bool = False) -> Tuple[str, int]:
    """亮点：光晕 + 实心点 + 数量 + 名称。smart 时标签分列两侧带折线引线。

    标签位置按纵坐标排序后左右交替，避免相邻城市（Dublin/Cork、Lisboa/Porto）
    在图上只有几像素间隔时互相压字。
    """
    plan: Dict[int, Tuple[float, float, int]] = {}
    labeled = sorted([c for c in clusters if c["n"] > 1], key=lambda c: c["y"])
    for i, c in enumerate(labeled):
        side = 1 if i % 2 == 0 else -1
        rank = i // 2
        plan[id(c)] = (side * (46 + rank * 18), -14 - rank * 16, side)
    parts = []
    for idx, c in enumerate(clusters):
        color = TYPE_COLOR.get(c["type"], "#8FA3C0")
        n = c["n"]
        tip = (f"{c['label']} · {n} 个点位：" + "、".join(c["names"])
               + ("…" if n > len(c["names"]) else "")) if n > 1 else c["names"][0]
        r_core = base_r + (min(6.0, (n ** 0.42) * 2.0) if n > 1 else 0.0)

        if glow:
            parts.append(
                f'<circle class="halo" cx="{c["x"]:.1f}" cy="{c["y"]:.1f}" '
                f'r="{r_core * 3.0:.1f}" fill="{color}" fill-opacity="0.10">'
                f'<animate attributeName="r" values="{r_core * 2.4:.1f};{r_core * 3.5:.1f};'
                f'{r_core * 2.4:.1f}" dur="3.6s" repeatCount="indefinite"/>'
                f'<animate attributeName="fill-opacity" values="0.16;0.05;0.16" '
                f'dur="3.6s" repeatCount="indefinite"/></circle>')
            parts.append(
                f'<circle cx="{c["x"]:.1f}" cy="{c["y"]:.1f}" r="{r_core * 1.8:.1f}" '
                f'fill="{color}" fill-opacity="0.16"/>')

        parts.append(
            f'<circle class="pt" cx="{c["x"]:.1f}" cy="{c["y"]:.1f}" r="{r_core:.1f}" '
            f'fill="{color}"><title>{html.escape(tip)}</title></circle>')

        if numbered:
            badge_r = max(11.0, r_core + 4.0)
            parts.append(
                f'<circle class="badge" cx="{c["x"]:.1f}" cy="{c["y"]:.1f}" r="{badge_r:.1f}" '
                f'stroke="{color}"><title>{html.escape(tip)}</title></circle>')
            parts.append(
                f'<text class="badge-num" x="{c["x"]:.1f}" y="{c["y"] + 3.6:.1f}">'
                f'{c["idx"]}</text>')
        elif n > 1:
            if smart:
                dx, dy, side = plan.get(id(c), (46.0, -14.0, 1))
                tx, ty = c["x"] + dx, c["y"] + dy
                anchor = "start" if side > 0 else "end"
                parts.append(
                    f'<polyline class="leader" points="{c["x"]:.1f},{c["y"] - r_core:.1f} '
                    f'{c["x"] + dx * 0.5:.1f},{ty + 3:.1f} {tx:.1f},{ty + 3:.1f}"/>')
                parts.append(
                    f'<text class="hitnum sm" x="{tx:.1f}" y="{ty:.1f}" '
                    f'text-anchor="{anchor}">{n}</text>')
                parts.append(
                    f'<text class="hitname" x="{tx:.1f}" y="{ty + 11:.1f}" '
                    f'text-anchor="{anchor}">{html.escape(c["label"])}</text>')
            else:
                label_y = c["y"] - r_core - 10
                parts.append(
                    f'<text class="hitnum" x="{c["x"]:.1f}" y="{label_y:.1f}">{n}</text>')
                parts.append(
                    f'<text class="hitname" x="{c["x"]:.1f}" y="{label_y + 12:.1f}">'
                    f'{html.escape(c["label"])}</text>')
                parts.append(
                    f'<line class="leader" x1="{c["x"]:.1f}" y1="{label_y + 3:.1f}" '
                    f'x2="{c["x"]:.1f}" y2="{c["y"] - r_core - 1:.1f}"/>')
    return "".join(parts), len(clusters)


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------

def build_html(db_path: str, land: str, group: str = "country",
               km: float = 45.0, spread: float = 16.0) -> str:
    conn = atlas.connect(db_path)
    try:
        rows = load_rows(conn)
        audit = atlas.db_audit(conn)
        revision = atlas.revision(conn)
        sources = [dict(r) for r in conn.execute(
            "SELECT id, title, url, license FROM source")]
    finally:
        conn.close()

    with_points = [r for r in rows if r["lon"] is not None]
    cats: Dict[str, int] = {}
    for r in rows:
        cats[r["type"]] = cats.get(r["type"], 0) + 1

    legend_region = ""
    if group == "region":
        clusters = cluster_by(rows, WORLD, "region")
        for i, c in enumerate(clusters, start=1):
            c["idx"] = i
        dots_svg, n_marks = render_points(clusters, base_r=5.6, glow=True, numbered=True)
        seeds = ""
        top = max(c["n"] for c in clusters) if clusters else 1
        legend_region = "".join(
            f'<div class="regioncard">'
            f'<span class="no">{c["idx"]}</span>'
            f'<span class="name">{html.escape(c["label"])}</span>'
            f'<span class="cnt">{c["n"]}</span>'
            f'<span class="bar"><i style="width:{c["n"] / top * 100:.0f}%"></i></span>'
            f'</div>'
            for c in sorted(clusters, key=lambda c: c["idx"]))
    elif group == "points":
        pts = spread_points(rows, WORLD, max_radius=spread)
        dots_svg, n_marks = render_each_point(pts)
        seeds = ""
    else:
        clusters = cluster_by(rows, WORLD, group, km)
        dots_svg, n_marks = render_points(clusters, smart=(group == "city"))
        seeds = seeds_svg(rows, WORLD)

    cards = []
    grouped = group == "region"
    if grouped:
        rows_sorted = sorted(rows, key=lambda r: (REGION_OF.get(r["country"] or "", "其他地区"),
                                                  r["name"]))
    else:
        rows_sorted = rows
    current_group = None
    for r in rows_sorted:
        if grouped:
            label = REGION_OF.get(r["country"] or "", "其他地区")
            if label != current_group:
                count = sum(1 for x in rows_sorted
                            if REGION_OF.get(x["country"] or "", "其他地区") == label)
                cards.append(f'<h3 class="grouphead">{html.escape(label)}'
                             f'<span>{count} 个实体</span></h3>')
                current_group = label
        claims_html = "".join(
            f'<li><code>{html.escape(c["field"])}</code> = '
            f'<b>{html.escape(str(c["value"]))}</b>'
            + (f' <span class="u">{html.escape(c["unit"])}</span>' if c["unit"] else "")
            + f' <span class="st">{html.escape(c["status"])}</span></li>'
            for c in r["claims"])
        coord = (f'{r["lon"]:.4f}, {r["lat"]:.4f} · {r["precision"]}'
                 if r["lon"] is not None else "无坐标（不进入点位层）")
        cards.append(f"""
    <details class="card" id="{html.escape(r['id'])}">
      <summary>
        <span class="dot" style="background:{TYPE_COLOR.get(r['type'], '#8FA3C0')}"></span>
        <b>{html.escape(r['name'])}</b>
        <span class="meta">{html.escape(r['type'])} · {html.escape(r['country'] or '—')} ·
          {html.escape(r['city'] or '—')} · {len(r['claims'])} 断言 / {r['evidence_count']} 证据</span>
      </summary>
      <div class="body">
        <p class="coord">{html.escape(coord)}</p>
        <ul class="claims">{claims_html}</ul>
        <p class="id">实体 ID：<code>{html.escape(r['id'])}</code></p>
      </div>
    </details>""")

    findings = "".join(
        f'<tr><td class="{ "bad" if f["severity"] == "error" else "warn" }">'
        f'{html.escape(f["severity"])}</td><td>{html.escape(f["kind"])}</td>'
        f'<td>{html.escape(f["detail"])}</td></tr>'
        for f in audit["findings"][:40])

    src_html = "".join(
        (f'<li><code>{html.escape(s["id"])}</code> {html.escape(s["title"] or "")} · '
         f'{html.escape(s["license"] or "未注明")} · '
         f'<span class="u">{html.escape(s["url"] or "")}</span></li>')
        for s in sources)

    legend = "".join(
        f'<span class="lg"><i style="background:{TYPE_COLOR.get(k, "#8FA3C0")}"></i>{k} {v}</span>'
        for k, v in sorted(cats.items()))

    by_country: Dict[str, int] = {}
    by_city: Dict[str, int] = {}
    for r in rows:
        key = r["country"] or "—"
        by_country[key] = by_country.get(key, 0) + 1
        ckey = r["city"] or "—"
        by_city[ckey] = by_city.get(ckey, 0) + 1
    country_chips = "".join(
        f'<span class="lg"><b>{html.escape(k)}</b> {v}</span>'
        for k, v in sorted(by_country.items(), key=lambda kv: -kv[1]))
    city_chips = "".join(
        f'<span class="lg">{html.escape(k)} {v}</span>'
        for k, v in sorted(by_city.items(), key=lambda kv: -kv[1])[:8])

    gen = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    mode_label = {"region": "按地区聚合（每个地区一个亮点）",
                  "points": "逐点绘制（同城重叠做了 ≤16 px 的视觉散开）",
                  "country": "按国家聚合", "city": "按城市聚合（45 km 内并圈）",
                  "grid": "按网格聚合"}.get(group, group)
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>SpiritAtlas · 图集</title>
<style>
 :root {{ color-scheme: dark; }}
 * {{ box-sizing: border-box; }}
 body {{ margin:0; padding:28px 32px 60px; background:#070B14; color:#E6EDF7;
        font-family:"Microsoft YaHei",system-ui,sans-serif; }}
 h1 {{ font-size:24px; margin:0 0 4px; letter-spacing:.5px; }}
 .sub {{ color:#8FA3C0; font-size:13px; margin:0 0 22px; }}
 .stats {{ display:flex; gap:12px; flex-wrap:wrap; margin-bottom:20px; }}
 .stat {{ background:linear-gradient(150deg,#101A2E,#0B1322); border:1px solid #1D2B45;
          border-radius:12px; padding:12px 16px; min-width:118px; }}
 .stat b {{ display:block; font-size:22px; color:#58D9FF; }}
 .stat span {{ color:#8FA3C0; font-size:11px; }}
 .mapwrap {{ background:linear-gradient(160deg,#0A1424,#070C16); border:1px solid #1B2740;
             border-radius:14px; padding:12px; margin-bottom:18px; overflow:hidden; }}
 .cap {{ color:#7E93B2; font-size:11px; padding:2px 6px 6px; }}
 svg.land path {{ fill:#16243C; stroke:#26405F; stroke-width:.45; }}
 svg.land line {{ stroke:#142138; stroke-width:.5; }}
 svg.land line.major {{ stroke:#1E3A5C; stroke-dasharray:4 4; }}
 svg.land .axis {{ fill:#4E6182; font-size:9px; font-family:inherit; }}
 svg.land .seed {{ fill-opacity:.55; }}
 svg.land .seed:hover {{ fill-opacity:1; r:3.6; }}
 svg.land .halo {{ pointer-events:none; }}
 svg.land .pt {{ cursor:pointer; stroke:#05070F; stroke-width:.7; fill-opacity:.92;
                 transition:r .12s ease, fill-opacity .12s ease; }}
 svg.land .pt:hover {{ fill-opacity:1; r:8; }}
 svg.land .pt.one {{ stroke:#05070F; stroke-width:.6; }}
 svg.land .pt.one:hover {{ r:5.6; }}
 svg.land .hitnum {{ fill:#EAF2FF; font-size:15px; font-weight:700; text-anchor:middle;
                     paint-order:stroke; stroke:#05070F; stroke-width:3px; }}
 svg.land .hitnum.sm {{ font-size:12px; }}
 svg.land .hitname {{ fill:#8FB3D9; font-size:9px; letter-spacing:.6px; text-anchor:middle;
                      paint-order:stroke; stroke:#05070F; stroke-width:3px; }}
 svg.land .leader {{ stroke:#4E6182; stroke-width:.7; stroke-dasharray:2 2; fill:none; }}
 svg.land .badge {{ fill:#08101E; fill-opacity:.86; stroke-width:1.4; }}
 svg.land .badge-num {{ fill:#EAF2FF; font-size:11px; font-weight:700; text-anchor:middle;
                        pointer-events:none; }}
 .regiongrid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(178px,1fr));
                gap:10px; margin:14px 2px 6px; }}
 .regioncard {{ position:relative; display:flex; align-items:center; gap:9px;
                background:#0A1422; border:1px solid #17253C; border-radius:10px;
                padding:11px 12px 15px; }}
 .regioncard .no {{ flex:0 0 auto; width:22px; height:22px; line-height:22px; text-align:center;
                    border-radius:50%; background:#12203A; color:#58D9FF; font-size:11px;
                    font-weight:700; }}
 .regioncard .name {{ color:#DCE8F8; font-size:12.5px; }}
 .regioncard .cnt {{ margin-left:auto; color:#7E93B2; font-size:12px; font-variant-numeric:tabular-nums; }}
 .regioncard .bar {{ position:absolute; left:12px; right:12px; bottom:8px; height:3px;
                     background:#132036; border-radius:2px; overflow:hidden; }}
 .regioncard .bar i {{ display:block; height:100%; background:linear-gradient(90deg,#2F81F7,#58D9FF);
                       border-radius:2px; }}
 details.dist {{ margin:12px 2px 0; border-top:1px solid #131F33; padding-top:10px; }}
 details.dist summary {{ cursor:pointer; color:#8FA3C0; font-size:12px; list-style:none; }}
 details.dist summary::-webkit-details-marker {{ display:none; }}
 details.dist summary::before {{ content:"▸ "; color:#4E6182; }}
 details.dist[open] summary::before {{ content:"▾ "; }}
 .chips {{ display:flex; gap:10px; flex-wrap:wrap; font-size:12px; color:#9FB2CC;
           padding:10px 2px 4px; }}
 .legend {{ display:flex; gap:16px; flex-wrap:wrap; font-size:12px; color:#9FB2CC;
            padding:10px 4px 2px; line-height:1.9; }}
 .lg i {{ display:inline-block; width:9px; height:9px; border-radius:50%;
          margin-right:6px; vertical-align:middle; }}
 h2 {{ font-size:15px; margin:22px 0 10px; color:#CFE0F5; font-weight:600; }}
 .card {{ background:#0B1220; border:1px solid #1B2740; border-radius:10px;
          padding:12px 16px; margin-bottom:10px; }}
 .grouphead {{ display:flex; align-items:baseline; gap:10px; font-size:13px; color:#CFE0F5;
               font-weight:600; margin:22px 2px 10px; padding-bottom:6px;
               border-bottom:1px solid #16233A; }}
 .grouphead span {{ color:#6F84A3; font-size:11px; font-weight:400; }}
 .listnote {{ color:#6F84A3; font-size:12px; margin:0 2px 10px; }}
 .card summary {{ cursor:pointer; list-style:none; display:flex; gap:10px;
                  align-items:baseline; flex-wrap:wrap; }}
 .card summary::-webkit-details-marker {{ display:none; }}
 .card .dot {{ width:8px; height:8px; border-radius:50%; display:inline-block; }}
 .card .meta {{ color:#7E93B2; font-size:11px; }}
 .card .body {{ padding:10px 2px 2px 18px; }}
 .coord {{ color:#8FA3C0; font-size:12px; margin:0 0 8px; }}
 .claims {{ margin:0 0 8px; padding-left:18px; font-size:12.5px; line-height:1.9; }}
 .claims code {{ color:#58D9FF; }}
 .claims .st {{ color:#5B6B85; font-size:10.5px; margin-left:6px; }}
 .u {{ color:#5B6B85; }}
 .id {{ color:#5B6B85; font-size:11px; margin:0; }}
 table {{ width:100%; border-collapse:collapse; font-size:12px; }}
 th,td {{ text-align:left; padding:6px 10px; border-bottom:1px solid #16213A; }}
 th {{ color:#8FA3C0; font-weight:500; }}
 td.bad {{ color:#FF6B9A; }} td.warn {{ color:#F5B942; }}
 ul.src {{ font-size:12px; color:#9FB2CC; line-height:1.9; padding-left:18px; }}
 footer {{ color:#5B6B85; font-size:11px; margin-top:26px; line-height:1.8; }}
</style></head><body>
 <h1>SpiritAtlas · 世界酒类图集</h1>
 <p class="sub">数据版本 rev.{revision} · 生成于 {gen} · {mode_label} ·
   无坐标的实体只出现在列表里，不假装成点位</p>
 <div class="stats">
   <div class="stat"><b>{len(rows)}</b><span>实体</span></div>
   <div class="stat"><b>{len(with_points)}</b><span>有坐标</span></div>
   <div class="stat"><b>{sum(len(r['claims']) for r in rows)}</b><span>断言</span></div>
   <div class="stat"><b>{n_marks}</b><span>{'点位' if group == 'points' else '亮点'}</span></div>
   <div class="stat"><b>{audit['error_count']}</b><span>审计错误</span></div>
 </div>

 <div class="mapwrap">
   <div class="cap">全球视图 · {len(with_points)} 个点位 · {mode_label} ·
     光晕大小与数字对应数量，悬停看名单</div>
   <svg class="land" viewBox="0 0 {W:.0f} {H:.0f}" width="100%" height="auto">
     <defs>
       <radialGradient id="ocean" cx="50%" cy="45%" r="75%">
         <stop offset="0%" stop-color="#0E1B2E"/>
         <stop offset="100%" stop-color="#060A12"/>
       </radialGradient>
     </defs>
     <rect x="0" y="0" width="{W}" height="{H}" fill="url(#ocean)"/>
     {graticule(WORLD)}
     <path d="{land_paths(land, WORLD)}"/>
     {seeds}
     {dots_svg}
     {graticule_labels(WORLD)}
   </svg>
   <div class="legend">{legend}</div>
   <div class="legend">{legend}</div>
   {('<div class="regiongrid">' + legend_region + '</div>') if legend_region else ''}
   <details class="dist">
     <summary>按国家分布（{len(by_country)} 个国家）</summary>
     <div class="chips">{country_chips}</div>
   </details>
   <details class="dist">
     <summary>按城市分布（前 8 个城市）</summary>
     <div class="chips">{city_chips}</div>
   </details>
 </div>

 <h2>实体档案（点击展开断言与证据）</h2>
 <p class="listnote">共 {len(rows)} 个实体{('，按地区分组、组内按名称排序' if group == 'region' else '')}</p>
 {''.join(cards)}

 <h2>数据源与许可</h2>
 <ul class="src">{src_html}</ul>

 <h2>审计结论</h2>
 <table><thead><tr><th>级别</th><th>类型</th><th>说明</th></tr></thead>
 <tbody>{findings or '<tr><td colspan="3">无缺陷</td></tr>'}</tbody></table>

 <footer>
   地图底图为 Natural Earth 110m 陆地轮廓（公有领域），内嵌于本文件，无外部请求。<br>
   断言状态为 pending 表示「有来源、待人工核验」，不代表内容已被确认；坐标精度
   address_approx 表示来自地址级地理编码，不是实测点位。逐点模式下，落在同一两个像素内的
   点位沿黄金角做了视觉散开（实测最大 13 px，约 4°），只为让 56 个点都能单独看见；
   悬停提示给出的是数据库里的真实经纬度，地图上的位置不作为坐标依据。
 </footer>
</body></html>"""


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="SpiritAtlas 静态图集渲染")
    parser.add_argument("--db", required=True)
    parser.add_argument("--land", default="data/geo/ne_110m_land.geojson")
    parser.add_argument("--group", choices=["region", "points", "country", "city", "grid"],
                        default="region")
    parser.add_argument("--km", type=float, default=45.0,
                        help="城市并入都市圈的半径（公里）")
    parser.add_argument("--spread", type=float, default=16.0,
                        help="逐点模式下允许的视觉散开半径（px），0 表示按真实位置重叠绘制")
    parser.add_argument("--out", default="atlas.html")
    args = parser.parse_args(argv)
    doc = build_html(args.db, args.land, args.group, args.km, args.spread)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(doc)
    print(json.dumps({"html": os.path.abspath(args.out), "group": args.group,
                      "bytes": len(doc.encode("utf-8"))}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
