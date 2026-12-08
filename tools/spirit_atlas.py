#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SpiritAtlas 数据与查询引擎（可执行原型）
========================================

对应《SpiritAtlas 四阶段开发实施与模型操作指南》T04/T06/T07/T09/T12 的本地可运行部分：
实体-断言-证据三层数据模型、参数化检索、视野/邻近空间查询、字段比较、确定性统计、
证据链追溯、数据质量审计与 GeoJSON/CSV 导出。

设计约束
--------
1. 断言(claim)是唯一事实层，实体上的展示字段全部由断言投影，冲突用多条断言并列，不覆盖。
2. 每条断言的证据必须落到 source_id + locator，未解析引用单独计数，不伪造替代引用。
3. 坐标一律 WGS84、GeoJSON 顺序 [lon, lat]；0,0 视为未知，country/region 级不进入点位层。
4. 统计一律带分母、口径、数据版本与生成时间，不把本库占比说成全球产量或市场份额。
5. is_test_fixture=1 的记录可入库、可查询，但审计始终单列，生产口径默认排除。
6. 导入幂等：同一载荷 checksum 只提交一次，失败整批回滚，不破坏上一版本。

用法
----
    python spirit_atlas.py --db atlas.db init
    python spirit_atlas.py --db atlas.db import seed.json --preview
    python spirit_atlas.py --db atlas.db import seed.json --commit
    python spirit_atlas.py --db atlas.db search 威士忌 --types product,brand
    python spirit_atlas.py --db atlas.db entity product:demo-01
    python spirit_atlas.py --db atlas.db spatial --bbox -10,35,30,60
    python spirit_atlas.py --db atlas.db spatial --near place:demo-paris --radius 300
    python spirit_atlas.py --db atlas.db compare product:demo-01 product:demo-02
    python spirit_atlas.py --db atlas.db aggregate --group-by country_code
    python spirit_atlas.py --db atlas.db evidence --claim claim:demo-01-abv
    python spirit_atlas.py --db atlas.db audit
    python spirit_atlas.py --db atlas.db export geojson --out points.geojson
    python spirit_atlas.py --db atlas.db demo

依赖：标准库 sqlite3 only
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import unicodedata
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

SCHEMA_VERSION = 1
POINT_PRECISIONS = ("facility_exact", "address_approx")
ENTITY_TYPES = ("category", "place", "region", "facility", "brand", "product",
                "product_variant", "craft", "culture")

DDL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source (
    id            TEXT PRIMARY KEY,
    url           TEXT,
    title         TEXT,
    publisher     TEXT,
    retrieved_at  TEXT,
    license       TEXT,
    reuse_policy  TEXT,
    checksum      TEXT
);

CREATE TABLE IF NOT EXISTS entity (
    id               TEXT PRIMARY KEY,
    type             TEXT NOT NULL,
    canonical_name   TEXT NOT NULL,
    country_code     TEXT,
    status           TEXT NOT NULL DEFAULT 'pending',
    is_test_fixture  INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entity_name (
    entity_id       TEXT NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
    language        TEXT NOT NULL,
    name            TEXT NOT NULL,
    name_type       TEXT NOT NULL DEFAULT 'alias',
    normalized_name TEXT NOT NULL,
    source_id       TEXT REFERENCES source(id),
    PRIMARY KEY (entity_id, language, name, name_type)
);

CREATE TABLE IF NOT EXISTS claim (
    id               TEXT PRIMARY KEY,
    entity_id        TEXT NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
    field            TEXT NOT NULL,
    value_json       TEXT,
    unit             TEXT,
    qualifiers_json  TEXT,
    status           TEXT NOT NULL DEFAULT 'pending',
    valid_from       TEXT,
    valid_to         TEXT
);

CREATE TABLE IF NOT EXISTS claim_evidence (
    claim_id      TEXT NOT NULL REFERENCES claim(id) ON DELETE CASCADE,
    source_id     TEXT,
    source_locator TEXT NOT NULL,
    excerpt       TEXT,
    review_status TEXT NOT NULL DEFAULT 'pending',
    PRIMARY KEY (claim_id, source_id, source_locator)
);

CREATE TABLE IF NOT EXISTS relation (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id  TEXT NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
    predicate   TEXT NOT NULL,
    object_id   TEXT NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
    valid_from  TEXT,
    valid_to    TEXT,
    claim_id    TEXT REFERENCES claim(id)
);

CREATE TABLE IF NOT EXISTS geometry (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id     TEXT NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
    geometry_type TEXT NOT NULL,
    geojson       TEXT NOT NULL,
    lon           REAL,
    lat           REAL,
    precision     TEXT NOT NULL DEFAULT 'unknown',
    crs           TEXT NOT NULL DEFAULT 'EPSG:4326',
    source_id     TEXT REFERENCES source(id),
    observed_at   TEXT
);

CREATE TABLE IF NOT EXISTS external_id (
    entity_id    TEXT NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
    namespace    TEXT NOT NULL,
    external_key TEXT NOT NULL,
    UNIQUE (namespace, external_key)
);

CREATE TABLE IF NOT EXISTS import_batch (
    id             TEXT PRIMARY KEY,
    source_key     TEXT,
    started_at     TEXT,
    finished_at    TEXT,
    status         TEXT,
    counts_json    TEXT,
    checksum       TEXT,
    schema_version INTEGER
);

CREATE TABLE IF NOT EXISTS change_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id    TEXT,
    entity_id   TEXT,
    operation   TEXT,
    before_json TEXT,
    after_json  TEXT,
    timestamp   TEXT
);

CREATE INDEX IF NOT EXISTS idx_entity_type ON entity(type);
CREATE INDEX IF NOT EXISTS idx_entity_country ON entity(country_code);
CREATE INDEX IF NOT EXISTS idx_claim_entity ON claim(entity_id);
CREATE INDEX IF NOT EXISTS idx_name_norm ON entity_name(normalized_name);
CREATE INDEX IF NOT EXISTS idx_geom_lonlat ON geometry(lon, lat);
CREATE INDEX IF NOT EXISTS idx_rel_subject ON relation(subject_id);
"""


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def norm_text(text: str) -> str:
    if not text:
        return ""
    t = unicodedata.normalize("NFKC", text).lower()
    t = re.sub(r"[\s\u3000]+", "", t)
    t = re.sub(r"[·・,，。.、:：;；'\"“”‘’()（）\[\]【】\-—_/\\|]+", "", t)
    return t


def bigrams(text: str) -> set:
    n = norm_text(text)
    if len(n) <= 1:
        return {n} if n else set()
    return {n[i:i + 2] for i in range(len(n) - 1)}


def connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_meta(conn: sqlite3.Connection, key: str, default: Optional[str] = None) -> Optional[str]:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


def revision(conn: sqlite3.Connection) -> int:
    try:
        return int(get_meta(conn, "dataset_revision", "0"))
    except (TypeError, ValueError):
        return 0


def haversine_km(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# 初始化
# ---------------------------------------------------------------------------

def db_init(db_path: str) -> Dict[str, Any]:
    parent = os.path.dirname(os.path.abspath(db_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    fresh = not os.path.exists(db_path)
    conn = connect(db_path)
    with conn:
        conn.executescript(DDL)
        if get_meta(conn, "schema_version") is None:
            set_meta(conn, "schema_version", str(SCHEMA_VERSION))
            set_meta(conn, "dataset_revision", "0")
            set_meta(conn, "created_at", now_iso())
    defs = [r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table','index') ORDER BY name")]
    conn.close()
    return {"db": os.path.abspath(db_path), "created": fresh, "objects": len(defs),
            "schema_version": SCHEMA_VERSION}


# ---------------------------------------------------------------------------
# 导入（预览 / 提交，幂等 + 事务）
# ---------------------------------------------------------------------------

def payload_checksum(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _validate_payload(payload: Dict[str, Any]) -> List[str]:
    errs: List[str] = []
    if payload.get("schema_version") != SCHEMA_VERSION:
        errs.append(f"schema_version 必须为 {SCHEMA_VERSION}")
    src_ids = set()
    for s in payload.get("sources", []):
        if not s.get("id"):
            errs.append("source 缺少 id")
            continue
        src_ids.add(s["id"])
        if not s.get("license"):
            errs.append(f"source {s['id']} 缺少 license 字段")
    ent_ids = set()
    for e in payload.get("entities", []):
        eid = e.get("id")
        if not eid:
            errs.append("entity 缺少 id")
            continue
        if eid in ent_ids:
            errs.append(f"entity id 重复: {eid}")
        ent_ids.add(eid)
        if e.get("type") not in ENTITY_TYPES:
            errs.append(f"{eid} 的 type 非法: {e.get('type')}")
        if not e.get("canonical_name"):
            errs.append(f"{eid} 缺少 canonical_name")
        for c in e.get("claims", []):
            if not c.get("field"):
                errs.append(f"{eid} 的 claim 缺少 field")
            for ev in c.get("evidence", []):
                if ev.get("source_id") and ev["source_id"] not in src_ids:
                    errs.append(f"{eid}/{c.get('field')} 证据引用了未声明来源 {ev['source_id']}")
                if not ev.get("locator"):
                    errs.append(f"{eid}/{c.get('field')} 证据缺少 locator")
        geo = e.get("geometry")
        if geo:
            coords = geo.get("coordinates") or []
            if geo.get("type") == "Point":
                if len(coords) != 2:
                    errs.append(f"{eid} 的 Point 坐标维度错误")
                else:
                    lon, lat = coords
                    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                        errs.append(f"{eid} 坐标越界: {coords}")
            if geo.get("precision") not in POINT_PRECISIONS + ("region", "country", "unknown"):
                errs.append(f"{eid} 的 geometry.precision 非法: {geo.get('precision')}")
    return errs


def import_payload(conn: sqlite3.Connection, payload: Dict[str, Any],
                   mode: str = "preview") -> Dict[str, Any]:
    errs = _validate_payload(payload)
    if errs:
        return {"status": "rejected", "errors": errs}

    checksum = payload_checksum(payload)
    batch_id = "batch-" + checksum[:16]

    existing = conn.execute("SELECT * FROM import_batch WHERE checksum = ? AND status = 'committed'",
                            (checksum,)).fetchone()
    summary: Dict[str, Any] = {
        "batch_id": batch_id,
        "checksum": checksum,
        "source_key": payload.get("source_key"),
        "new_entities": [], "existing_entities": [], "duplicate_candidates": [],
        "new_claims": 0, "new_evidence": 0, "new_relations": 0, "new_geometries": 0,
        "new_sources": 0, "dataset_revision": revision(conn),
    }
    if existing:
        summary["status"] = "noop"
        summary["reason"] = "同一载荷已提交，导入幂等"
        summary["batch_id"] = existing["id"]
        return summary

    seen_names: Dict[Tuple[str, str], str] = {}
    for row in conn.execute("SELECT id, type, canonical_name FROM entity"):
        seen_names[(row["type"], norm_text(row["canonical_name"]))] = row["id"]

    for e in payload.get("entities", []):
        eid = e["id"]
        row = conn.execute("SELECT id, canonical_name FROM entity WHERE id = ?", (eid,)).fetchone()
        if row:
            summary["existing_entities"].append(eid)
        else:
            summary["new_entities"].append(eid)
        key = (e["type"], norm_text(e["canonical_name"]))
        other = seen_names.get(key)
        if other and other != eid:
            summary["duplicate_candidates"].append(
                {"new": eid, "existing": other, "reason": "同类型同规范化名称"})
        else:
            seen_names[key] = eid
        summary["new_claims"] += len(e.get("claims", []))
        for c in e.get("claims", []):
            summary["new_evidence"] += len(c.get("evidence", []))
        summary["new_relations"] += len(e.get("relations", []))
        if e.get("geometry"):
            summary["new_geometries"] += 1
    summary["new_sources"] = len(payload.get("sources", []))

    if mode == "preview":
        summary["status"] = "preview"
        return summary

    ts = now_iso()
    try:
        cur = conn.cursor()
        cur.execute("INSERT INTO import_batch(id, source_key, started_at, status, checksum, schema_version) "
                    "VALUES(?,?,?,?,?,?)",
                    (batch_id, payload.get("source_key"), ts, "running", checksum, SCHEMA_VERSION))
        for s in payload.get("sources", []):
            cur.execute("INSERT INTO source(id, url, title, publisher, retrieved_at, license, reuse_policy, checksum) "
                        "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                        "url=excluded.url, title=excluded.title, publisher=excluded.publisher, "
                        "retrieved_at=excluded.retrieved_at, license=excluded.license, "
                        "reuse_policy=excluded.reuse_policy",
                        (s["id"], s.get("url"), s.get("title"), s.get("publisher"),
                         s.get("retrieved_at"), s.get("license"), s.get("reuse_policy"),
                         s.get("checksum")))

        for e in payload.get("entities", []):
            eid = e["id"]
            before = cur.execute("SELECT id, canonical_name FROM entity WHERE id = ?", (eid,)).fetchone()
            before_json = json.dumps(dict(before), ensure_ascii=False) if before else None
            cur.execute(
                "INSERT INTO entity(id, type, canonical_name, country_code, status, is_test_fixture, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                "canonical_name=excluded.canonical_name, country_code=excluded.country_code, "
                "status=excluded.status, updated_at=excluded.updated_at",
                (eid, e["type"], e["canonical_name"], e.get("country_code"),
                 e.get("status", "pending"), 1 if e.get("is_test_fixture") else 0, ts, ts))
            after_json = json.dumps({"id": eid, "canonical_name": e["canonical_name"]}, ensure_ascii=False)
            cur.execute("INSERT INTO change_log(batch_id, entity_id, operation, before_json, after_json, timestamp) "
                        "VALUES(?,?,?,?,?,?)",
                        (batch_id, eid, "upsert" if before else "insert", before_json, after_json, ts))

            for n in e.get("names", []):
                cur.execute("INSERT OR REPLACE INTO entity_name(entity_id, language, name, name_type, "
                            "normalized_name, source_id) VALUES(?,?,?,?,?,?)",
                            (eid, n.get("language", "und"), n["name"], n.get("name_type", "alias"),
                             norm_text(n["name"]), n.get("source_id")))

            for c in e.get("claims", []):
                cid = c.get("id") or f"claim:{eid}:{c['field']}:{hashlib.sha1(json.dumps(c.get('value'), sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:8]}"
                cur.execute("INSERT OR REPLACE INTO claim(id, entity_id, field, value_json, unit, "
                            "qualifiers_json, status, valid_from, valid_to) VALUES(?,?,?,?,?,?,?,?,?)",
                            (cid, eid, c["field"],
                             json.dumps(c.get("value"), ensure_ascii=False),
                             c.get("unit"), json.dumps(c.get("qualifiers"), ensure_ascii=False),
                             c.get("status", "pending"), c.get("valid_from"), c.get("valid_to")))
                for ev in c.get("evidence", []):
                    cur.execute("INSERT OR REPLACE INTO claim_evidence(claim_id, source_id, source_locator, "
                                "excerpt, review_status) VALUES(?,?,?,?,?)",
                                (cid, ev.get("source_id"), ev.get("locator", ""),
                                 ev.get("excerpt"), ev.get("review_status", "pending")))

            for r in e.get("relations", []):
                cur.execute("INSERT INTO relation(subject_id, predicate, object_id, valid_from, valid_to, claim_id) "
                            "VALUES(?,?,?,?,?,?)",
                            (eid, r["predicate"], r["object_id"], r.get("valid_from"),
                             r.get("valid_to"), r.get("claim_id")))

            geo = e.get("geometry")
            if geo:
                coords = geo.get("coordinates") or [None, None]
                lon = coords[0] if geo.get("type") == "Point" else None
                lat = coords[1] if geo.get("type") == "Point" else None
                cur.execute("DELETE FROM geometry WHERE entity_id = ?", (eid,))
                cur.execute("INSERT INTO geometry(entity_id, geometry_type, geojson, lon, lat, precision, "
                            "crs, source_id, observed_at) VALUES(?,?,?,?,?,?,?,?,?)",
                            (eid, geo.get("type", "Point"),
                             json.dumps(geo, ensure_ascii=False), lon, lat,
                             geo.get("precision", "unknown"), geo.get("crs", "EPSG:4326"),
                             geo.get("source_id"), geo.get("observed_at")))

            for ext in e.get("external_ids", []):
                cur.execute("INSERT OR REPLACE INTO external_id(entity_id, namespace, external_key) "
                            "VALUES(?,?,?)", (eid, ext["namespace"], ext["external_key"]))

        counts = {k: (len(v) if isinstance(v, list) else v) for k, v in summary.items()
                  if k in ("new_entities", "new_claims", "new_evidence", "new_relations",
                           "new_geometries", "new_sources")}
        counts = {"entities": len(summary["new_entities"]), "claims": summary["new_claims"],
                  "evidence": summary["new_evidence"], "relations": summary["new_relations"],
                  "geometries": summary["new_geometries"], "sources": summary["new_sources"]}
        new_rev = revision(conn) + 1
        set_meta(conn, "dataset_revision", str(new_rev))
        cur.execute("UPDATE import_batch SET status='committed', finished_at=?, counts_json=? WHERE id=?",
                    (now_iso(), json.dumps(counts, ensure_ascii=False), batch_id))
        conn.commit()
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        return {"status": "failed", "error": repr(exc), "batch_id": batch_id,
                "note": "整批回滚，上一版本数据保持不变"}

    summary["status"] = "committed"
    summary["dataset_revision"] = new_rev
    summary["counts"] = counts
    return summary


# ---------------------------------------------------------------------------
# 检索
# ---------------------------------------------------------------------------

def db_search(conn: sqlite3.Connection, query: str, types: Optional[Sequence[str]] = None,
              filters: Optional[Dict[str, Any]] = None, limit: int = 20) -> Dict[str, Any]:
    limit = max(1, min(int(limit), 100))
    q_norm = norm_text(query)
    q_bg = bigrams(query)

    sql = ("SELECT e.id, e.type, e.canonical_name, e.country_code, e.status, e.is_test_fixture, "
           "       n.name AS match_name, n.language AS match_language "
           "FROM entity e LEFT JOIN entity_name n ON n.entity_id = e.id")
    params: List[Any] = []
    where: List[str] = []
    if types:
        where.append("e.type IN (" + ",".join("?" for _ in types) + ")")
        params.extend(types)
    filters = filters or {}
    if filters.get("country_code"):
        where.append("e.country_code = ?")
        params.append(filters["country_code"])
    if where:
        sql += " WHERE " + " AND ".join(where)

    candidates: Dict[str, Dict[str, Any]] = {}
    for row in conn.execute(sql, params):
        names = [row["canonical_name"]] + ([row["match_name"]] if row["match_name"] else [])
        best = 0.0
        reason = ""
        for name in names:
            if not name:
                continue
            n_norm = norm_text(name)
            if n_norm == q_norm:
                score, why = 100.0, "exact"
            elif n_norm.startswith(q_norm) and q_norm:
                score, why = 85.0, "prefix"
            elif q_norm and q_norm in n_norm:
                score, why = 70.0, "substring"
            else:
                shared = q_bg & bigrams(name)
                ratio = len(shared) / max(1, len(q_bg))
                score, why = 40.0 * ratio, ("bigram" if shared else "")
            if score > best:
                best, reason = score, why
        if best <= 0 or best < 35.0:
            # 二元组偶然重叠（如 dublin 与 gremlin 共享 "in"）不足以构成命中
            continue
        rec = candidates.get(row["id"])
        payload = {
            "entity_id": row["id"], "type": row["type"], "canonical_name": row["canonical_name"],
            "country_code": row["country_code"], "status": row["status"],
            "is_test_fixture": bool(row["is_test_fixture"]),
            "score": round(best, 1), "match": reason,
        }
        if rec is None or payload["score"] > rec["score"]:
            candidates[row["id"]] = payload

    ranked = sorted(candidates.values(), key=lambda r: (-r["score"], r["entity_id"]))[:limit]
    return {"query": query, "dataset_revision": revision(conn), "limit": limit,
            "returned": len(ranked), "data": ranked}


def db_entity(conn: sqlite3.Connection, entity_id: str,
              predicates: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM entity WHERE id = ?", (entity_id,)).fetchone()
    if not row:
        return {"error": "entity_not_found", "entity_id": entity_id}

    names = [dict(r) for r in conn.execute(
        "SELECT language, name, name_type, source_id FROM entity_name WHERE entity_id = ? "
        "ORDER BY language, name", (entity_id,))]

    claims: List[Dict[str, Any]] = []
    for c in conn.execute("SELECT * FROM claim WHERE entity_id = ? ORDER BY field, id", (entity_id,)):
        ev = [dict(r) for r in conn.execute(
            "SELECT source_id, source_locator, excerpt, review_status FROM claim_evidence "
            "WHERE claim_id = ?", (c["id"],))]
        claims.append({
            "claim_id": c["id"], "field": c["field"],
            "value": json.loads(c["value_json"]) if c["value_json"] else None,
            "unit": c["unit"], "status": c["status"], "evidence": ev,
        })

    rel_sql = "SELECT predicate, object_id, valid_from, valid_to, claim_id FROM relation WHERE subject_id = ?"
    params: List[Any] = [entity_id]
    if predicates:
        rel_sql += " AND predicate IN (" + ",".join("?" for _ in predicates) + ")"
        params.extend(predicates)
    relations = [dict(r) for r in conn.execute(rel_sql, params)]
    incoming = [dict(r) for r in conn.execute(
        "SELECT subject_id, predicate, claim_id FROM relation WHERE object_id = ?", (entity_id,))]

    geos = [dict(r) for r in conn.execute(
        "SELECT geometry_type, geojson, precision, crs, source_id, observed_at FROM geometry "
        "WHERE entity_id = ?", (entity_id,))]
    for g in geos:
        g["geojson"] = json.loads(g["geojson"]) if g["geojson"] else None

    fields_with_claim = {c["field"]: c["status"] for c in claims}
    return {
        "entity": dict(row),
        "names": names,
        "claims": claims,
        "relations": relations,
        "incoming_relations": incoming,
        "geometries": geos,
        "field_status": fields_with_claim,
        "dataset_revision": revision(conn),
    }


# ---------------------------------------------------------------------------
# 空间查询
# ---------------------------------------------------------------------------

def _split_bbox(west: float, south: float, east: float, north: float) -> List[Tuple[float, float, float, float]]:
    if west <= east:
        return [(west, south, east, north)]
    # 反经线：拆成东西两段，避免跨 180 度查询漏结果
    return [(west, south, 180.0, north), (-180.0, south, east, north)]


def db_spatial(conn: sqlite3.Connection, bbox: Optional[Sequence[float]] = None,
               near: Optional[str] = None, radius_km: float = 200.0,
               include_regions: bool = False, limit: int = 200) -> Dict[str, Any]:
    limit = max(1, min(int(limit), 500))
    base = ("SELECT e.id AS entity_id, e.type, e.canonical_name, e.country_code, "
            "       g.lon, g.lat, g.precision, g.source_id, e.is_test_fixture "
            "FROM geometry g JOIN entity e ON e.id = g.entity_id WHERE g.lon IS NOT NULL ")

    if near:
        ref = conn.execute("SELECT g.lon, g.lat, e.canonical_name FROM geometry g JOIN entity e "
                           "ON e.id = g.entity_id WHERE g.entity_id = ? LIMIT 1", (near,)).fetchone()
        if not ref:
            return {"error": "reference_not_found", "near": near}
        rows = conn.execute(base, ()).fetchall()
        items = []
        for r in rows:
            if r["entity_id"] == near:
                continue
            if not include_regions and r["precision"] not in POINT_PRECISIONS:
                continue
            if abs(r["lon"]) < 1e-9 and abs(r["lat"]) < 1e-9:
                continue
            dist = haversine_km(ref["lon"], ref["lat"], r["lon"], r["lat"])
            if dist <= radius_km:
                items.append({**dict(r), "distance_km": round(dist, 1)})
        items.sort(key=lambda r: r["distance_km"])
        return {"mode": "near", "reference": near, "radius_km": radius_km,
                "returned": len(items[:limit]), "data": items[:limit],
                "dataset_revision": revision(conn)}

    if not bbox or len(bbox) != 4:
        return {"error": "bbox_required", "detail": "需要 --bbox west,south,east,north 或 --near"}
    west, south, east, north = [float(v) for v in bbox]
    if not (-180 <= west <= 180 and -180 <= east <= 180 and -90 <= south <= 90 and -90 <= north <= 90):
        return {"error": "bbox_out_of_range"}
    if south >= north:
        return {"error": "bbox_inverted", "detail": "south 必须小于 north"}

    items: List[Dict[str, Any]] = []
    for w, s, e_, n in _split_bbox(west, south, east, north):
        sql = base + " AND g.lon BETWEEN ? AND ? AND g.lat BETWEEN ? AND ?"
        params: List[Any] = [w, e_, s, n]
        if not include_regions:
            sql += " AND g.precision IN (" + ",".join("?" for _ in POINT_PRECISIONS) + ")"
            params.extend(POINT_PRECISIONS)
        sql += " ORDER BY e.id LIMIT 1000"
        for r in conn.execute(sql, params):
            if abs(r["lon"]) < 1e-9 and abs(r["lat"]) < 1e-9:
                continue
            items.append(dict(r))
    uniq = {r["entity_id"]: r for r in items}
    items = list(uniq.values())[:limit]
    excluded = conn.execute(
        "SELECT COUNT(*) AS c FROM geometry WHERE precision IN ('region','country')").fetchone()["c"]
    return {"mode": "bbox", "bbox": [west, south, east, north], "antimeridian_split": west > east,
            "returned": len(items), "excluded_non_point_geometries": excluded,
            "data": items, "dataset_revision": revision(conn)}


# ---------------------------------------------------------------------------
# 比较与统计
# ---------------------------------------------------------------------------

DEFAULT_COMPARE_FIELDS = ("abv_percent", "country_code", "category", "ingredients",
                          "cask_type", "age_years", "produced_at")


def db_compare(conn: sqlite3.Connection, entity_ids: Sequence[str],
               fields: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    if not 2 <= len(entity_ids) <= 4:
        return {"error": "compare_arity", "detail": "比较对象数量须为 2–4"}
    fields = list(fields or DEFAULT_COMPARE_FIELDS)

    matrix: Dict[str, Dict[str, Any]] = {f: {} for f in fields}
    presence: Dict[str, Dict[str, int]] = {f: {} for f in fields}

    for eid in entity_ids:
        ent = conn.execute("SELECT id, canonical_name FROM entity WHERE id = ?", (eid,)).fetchone()
        if not ent:
            return {"error": "entity_not_found", "entity_id": eid}
        for f in fields:
            rows = conn.execute("SELECT id, value_json, unit, status FROM claim "
                                "WHERE entity_id = ? AND field = ? ORDER BY id", (eid, f)).fetchall()
            if not rows:
                matrix[f][eid] = None
                presence[f][eid] = 0
                continue
            matrix[f][eid] = [{"claim_id": r["id"],
                               "value": json.loads(r["value_json"]) if r["value_json"] else None,
                               "unit": r["unit"], "status": r["status"]} for r in rows]
            presence[f][eid] = len(rows)

    missing = [{"entity_id": eid, "field": f} for f in fields for eid in entity_ids
               if matrix[f][eid] is None]
    return {
        "entity_ids": list(entity_ids),
        "fields": fields,
        "matrix": matrix,
        "missing_cells": missing,
        "missing_ratio": round(len(missing) / (len(fields) * len(entity_ids)), 3),
        "note": "缺值保持为空，不补零；同一字段多值并列展示，不做跨类别质量排名。",
        "dataset_revision": revision(conn),
    }


def db_aggregate(conn: sqlite3.Connection, group_by: str = "country_code",
                 filters: Optional[Dict[str, Any]] = None,
                 include_fixtures: bool = False) -> Dict[str, Any]:
    if group_by not in ("country_code", "type", "category", "region"):
        return {"error": "group_by_invalid",
                "detail": "group_by 取值 country_code/type/category/region"}
    filters = filters or {}
    where: List[str] = []
    params: List[Any] = []
    if not include_fixtures:
        where.append("e.is_test_fixture = 0")
    if filters.get("type"):
        where.append("e.type = ?")
        params.append(filters["type"])
    if filters.get("country_code"):
        where.append("e.country_code = ?")
        params.append(filters["country_code"])
    clause = (" WHERE " + " AND ".join(where)) if where else ""

    if group_by in ("category", "region"):
        # 分类与产区来自断言层，不是 entity 表字段
        sql = (f"SELECT COALESCE(NULLIF(REPLACE(c.value_json, '\"', ''), 'null'), '(unknown)') AS grp, "
               f"COUNT(DISTINCT e.id) AS c FROM entity e "
               f"LEFT JOIN claim c ON c.entity_id = e.id AND c.field = ?{clause} "
               f"GROUP BY grp ORDER BY c DESC, grp")
        rows = conn.execute(sql, [group_by, *params]).fetchall()
    else:
        key_expr = "e.country_code" if group_by == "country_code" else "e.type"
        rows = conn.execute(
            f"SELECT COALESCE({key_expr}, '(unknown)') AS grp, COUNT(*) AS c "
            f"FROM entity e{clause} GROUP BY grp ORDER BY c DESC, grp", params).fetchall()
    denominator = conn.execute(f"SELECT COUNT(*) AS c FROM entity e{clause}", params).fetchone()["c"]

    covered_claims = conn.execute(
        f"SELECT COUNT(DISTINCT e.id) AS c FROM entity e JOIN claim c ON c.entity_id = e.id"
        f"{clause}").fetchone()["c"]
    covered_geo = conn.execute(
        f"SELECT COUNT(DISTINCT e.id) AS c FROM entity e JOIN geometry g ON g.entity_id = e.id"
        f"{clause}").fetchone()["c"]
    fixture_count = conn.execute("SELECT COUNT(*) AS c FROM entity WHERE is_test_fixture = 1").fetchone()["c"]

    result = {
        "group_by": group_by,
        "rows": [{"key": r["grp"], "count": r["c"]} for r in rows],
        "denominator": denominator,
        "scope_note": "分母为本库已收录实体数，不代表全球产量、销量或市场份额。",
        "coverage": {
            "with_any_claim": covered_claims,
            "with_geometry": covered_geo,
            "claim_coverage_ratio": round(covered_claims / denominator, 3) if denominator else 0.0,
            "geometry_coverage_ratio": round(covered_geo / denominator, 3) if denominator else 0.0,
        },
        "fixtures_in_library": fixture_count,
        "filters": filters,
        "dataset_revision": revision(conn),
        "generated_at": now_iso(),
    }
    if denominator == 0 and fixture_count:
        result["hint"] = "当前口径下没有可统计实体（库内仅有测试夹具），加 --include-fixtures 查看夹具分布。"
    return result


def db_evidence(conn: sqlite3.Connection, claim_ids: Optional[Sequence[str]] = None,
                source_ids: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    if not claim_ids and not source_ids:
        return {"error": "argument_required", "detail": "需要 --claim 或 --source"}
    out: Dict[str, Any] = {"claims": [], "sources": [], "dataset_revision": revision(conn)}

    for cid in claim_ids or []:
        claim = conn.execute("SELECT * FROM claim WHERE id = ?", (cid,)).fetchone()
        if not claim:
            out["claims"].append({"claim_id": cid, "error": "claim_not_found"})
            continue
        evs = []
        for ev in conn.execute("SELECT * FROM claim_evidence WHERE claim_id = ?", (cid,)):
            src = conn.execute("SELECT * FROM source WHERE id = ?", (ev["source_id"],)).fetchone() \
                if ev["source_id"] else None
            evs.append({"locator": ev["source_locator"], "excerpt": ev["excerpt"],
                        "review_status": ev["review_status"],
                        "source": dict(src) if src else None,
                        "source_resolved": src is not None})
        out["claims"].append({
            "claim_id": cid, "entity_id": claim["entity_id"], "field": claim["field"],
            "status": claim["status"], "evidence": evs,
            "unresolved_refs": sum(1 for e in evs if not e["source_resolved"]),
        })

    for sid in source_ids or []:
        src = conn.execute("SELECT * FROM source WHERE id = ?", (sid,)).fetchone()
        if not src:
            out["sources"].append({"source_id": sid, "error": "source_not_found"})
            continue
        used = conn.execute("SELECT COUNT(*) AS c FROM claim_evidence WHERE source_id = ?",
                            (sid,)).fetchone()["c"]
        out["sources"].append({**dict(src), "claims_using_source": used})
    return out


# ---------------------------------------------------------------------------
# 审计
# ---------------------------------------------------------------------------

def db_audit(conn: sqlite3.Connection) -> Dict[str, Any]:
    findings: List[Dict[str, Any]] = []

    def add(kind: str, severity: str, detail: str, payload: Any = None) -> None:
        findings.append({"kind": kind, "severity": severity, "detail": detail, "payload": payload})

    dup_rows = conn.execute(
        "SELECT type, canonical_name, COUNT(*) AS c, GROUP_CONCAT(id) AS ids FROM entity "
        "GROUP BY type, lower(replace(canonical_name, ' ', '')) HAVING c > 1").fetchall()
    for r in dup_rows:
        add("duplicate_name", "warning",
            f"{r['type']} / {r['canonical_name']} 出现 {r['c']} 条", r["ids"].split(","))

    norm_dups = conn.execute(
        "SELECT a.id AS a, b.id AS b, a.type AS t FROM entity a JOIN entity b "
        "ON a.id < b.id AND a.type = b.type AND a.canonical_name = b.canonical_name").fetchall()
    for r in norm_dups:
        add("exact_duplicate", "error", f"同一实体重复登记: {r['a']} / {r['b']}", [r["a"], r["b"]])

    no_ev = conn.execute(
        "SELECT c.id, c.entity_id, c.field, c.status FROM claim c "
        "WHERE c.status != 'unknown' AND NOT EXISTS "
        "(SELECT 1 FROM claim_evidence e WHERE e.claim_id = c.id)").fetchall()
    for r in no_ev:
        add("claim_without_evidence", "error",
            f"{r['entity_id']} 的 {r['field']} 断言缺少证据", r["id"])

    unresolved = conn.execute(
        "SELECT ce.claim_id, ce.source_id FROM claim_evidence ce "
        "LEFT JOIN source s ON s.id = ce.source_id "
        "WHERE ce.source_id IS NOT NULL AND s.id IS NULL").fetchall()
    for r in unresolved:
        add("unresolved_evidence_ref", "error",
            f"断言 {r['claim_id']} 引用了不存在的来源 {r['source_id']}", None)

    bad_abv = conn.execute(
        "SELECT id, entity_id, value_json FROM claim WHERE field = 'abv_percent'").fetchall()
    for r in bad_abv:
        try:
            val = float(json.loads(r["value_json"]))
        except (TypeError, ValueError):
            add("abv_not_numeric", "error", f"{r['entity_id']} 酒精度不是数值", r["id"])
            continue
        if not 0 < val <= 100:
            add("abv_out_of_range", "error",
                f"{r['entity_id']} 酒精度 {val} 超出 (0,100]", r["id"])

    zero = conn.execute("SELECT entity_id, lon, lat FROM geometry "
                        "WHERE lon IS NOT NULL AND ABS(lon) < 1e-9 AND ABS(lat) < 1e-9").fetchall()
    for r in zero:
        add("zero_coordinate", "warning",
            f"{r['entity_id']} 坐标为 0,0，按未知处理，不进入点位层", None)

    out_of_range = conn.execute(
        "SELECT entity_id, lon, lat FROM geometry WHERE lon IS NOT NULL AND "
        "(lon < -180 OR lon > 180 OR lat < -90 OR lat > 90)").fetchall()
    for r in out_of_range:
        add("coordinate_out_of_range", "error",
            f"{r['entity_id']} 坐标越界: {r['lon']},{r['lat']}", None)

    fixtures = conn.execute("SELECT id FROM entity WHERE is_test_fixture = 1").fetchall()
    if fixtures:
        add("fixture_in_library", "warning",
            f"库内存在 {len(fixtures)} 条测试夹具记录，生产统计默认排除",
            [r["id"] for r in fixtures][:20])

    total = conn.execute("SELECT COUNT(*) AS c FROM entity").fetchone()["c"]
    with_claim = conn.execute("SELECT COUNT(DISTINCT entity_id) AS c FROM claim").fetchone()["c"]
    with_geo = conn.execute("SELECT COUNT(DISTINCT entity_id) AS c FROM geometry").fetchone()["c"]
    src_count = conn.execute("SELECT COUNT(*) AS c FROM source").fetchone()["c"]
    licences = [r["license"] for r in conn.execute(
        "SELECT DISTINCT license FROM source WHERE license IS NOT NULL")]

    errors = [f for f in findings if f["severity"] == "error"]
    return {
        "database": "sqlite",
        "dataset_revision": revision(conn),
        "counts": {"entities": total, "claims": conn.execute(
            "SELECT COUNT(*) AS c FROM claim").fetchone()["c"], "sources": src_count,
            "geometries": conn.execute("SELECT COUNT(*) AS c FROM geometry").fetchone()["c"]},
        "coverage": {
            "entity_with_claim_ratio": round(with_claim / total, 3) if total else 0.0,
            "entity_with_geometry_ratio": round(with_geo / total, 3) if total else 0.0,
        },
        "licenses": licences,
        "findings": findings,
        "error_count": len(errors),
        "warning_count": len(findings) - len(errors),
        "ok": len(errors) == 0,
        "audited_at": now_iso(),
    }


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------

def db_export(conn: sqlite3.Connection, fmt: str) -> Dict[str, Any]:
    if fmt == "geojson":
        features = []
        for r in conn.execute(
                "SELECT e.id, e.type, e.canonical_name, e.country_code, g.geojson, g.precision "
                "FROM geometry g JOIN entity e ON e.id = g.entity_id WHERE g.geometry_type = 'Point'"):
            geo = json.loads(r["geojson"])
            features.append({
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": geo["coordinates"]},
                "properties": {"entity_id": r["id"], "type": r["type"],
                               "name": r["canonical_name"], "country_code": r["country_code"],
                               "precision": r["precision"]},
            })
        return {"type": "FeatureCollection",
                "name": "spirit-atlas-points",
                "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}},
                "dataset_revision": revision(conn),
                "features": features}

    if fmt == "csv":
        rows = []
        for e in conn.execute("SELECT id, type, canonical_name, country_code FROM entity ORDER BY id"):
            claims = {r["field"]: r["value_json"] for r in conn.execute(
                "SELECT field, value_json FROM claim WHERE entity_id = ?", (e["id"],))}
            rows.append({
                "entity_id": e["id"], "type": e["type"], "canonical_name": e["canonical_name"],
                "country_code": e["country_code"] or "",
                "abv_percent": (json.loads(claims["abv_percent"]) if claims.get("abv_percent") else ""),
                "category": (json.loads(claims["category"]) if claims.get("category") else ""),
                "claim_count": len(claims),
            })
        return {"format": "csv", "dataset_revision": revision(conn), "rows": rows}

    return {"error": "format_invalid", "detail": "支持 geojson / csv"}


def csv_text(rows: List[Dict[str, Any]]) -> str:
    if not rows:
        return ""
    headers = list(rows[0].keys())
    lines = [",".join(headers)]
    for r in rows:
        cells = []
        for h in headers:
            val = str(r.get(h, ""))
            if any(ch in val for ch in ',"\n'):
                val = '"' + val.replace('"', '""') + '"'
            cells.append(val)
        lines.append(",".join(cells))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 演示夹具（合成数据，全部标记 is_test_fixture）
# ---------------------------------------------------------------------------

def demo_payload() -> Dict[str, Any]:
    sources = [
        {"id": "src:fixture-manual", "url": None, "title": "合成夹具说明书（测试用）",
         "publisher": "本地夹具", "retrieved_at": "2026-12-07",
         "license": "CC0-1.0-synthetic", "reuse_policy": "仅本地测试，不得作为事实数据发布"},
        {"id": "src:fixture-registry", "url": None, "title": "合成产区登记样例",
         "publisher": "本地夹具", "retrieved_at": "2026-12-07",
         "license": "CC0-1.0-synthetic", "reuse_policy": "仅本地测试"},
    ]

    specs = [
        ("01", "demo-single-malt", "单一麦芽样例 A", "facility:demo-speyside", "GB", 43.0, "whisky", 12),
        ("02", "demo-single-malt-b", "单一麦芽样例 B", "facility:demo-speyside", "GB", 46.0, "whisky", 15),
        ("03", "demo-blend", "调和威士忌样例", "facility:demo-highland", "GB", 40.0, "whisky", None),
        ("04", "demo-bourbon", "波本样例", "facility:demo-kentucky", "US", 45.0, "whisky", 4),
        ("05", "demo-cognac", "干邑样例", "facility:demo-cognac", "FR", 40.0, "brandy", 10),
        ("06", "demo-armagnac", "雅文邑样例", "facility:demo-armagnac", "FR", 42.0, "brandy", 8),
        ("07", "demo-sake", "纯米吟酿样例", "facility:demo-niigata", "JP", 15.5, "sake", None),
        ("08", "demo-baijiu", "浓香白酒样例", "facility:demo-luzhou", "CN", 52.0, "baijiu", 5),
        ("09", "demo-soju", "烧酒样例", "facility:demo-jeju", "KR", 25.0, "soju", None),
        ("10", "demo-riesling", "雷司令样例", "facility:demo-mosel", "DE", 11.0, "wine", 3),
        ("11", "demo-rum", "农业朗姆样例", "facility:demo-martinique", "FR", 50.0, "rum", 6),
        ("12", "demo-gin", "干金样例", "facility:demo-london", "GB", 47.0, "gin", None),
    ]

    facilities = [
        ("facility:demo-speyside", "Speyside 合成蒸馏厂", "GB", -3.30, 57.45),
        ("facility:demo-highland", "Highland 合成蒸馏厂", "GB", -4.20, 57.10),
        ("facility:demo-kentucky", "Kentucky 合成蒸馏厂", "US", -85.75, 38.20),
        ("facility:demo-cognac", "Cognac 合成蒸馏厂", "FR", -0.33, 45.70),
        ("facility:demo-armagnac", "Armagnac 合成蒸馏厂", "FR", 0.20, 43.80),
        ("facility:demo-niigata", "新潟合成酒藏", "JP", 139.05, 37.90),
        ("facility:demo-luzhou", "泸州合成酒厂", "CN", 105.44, 28.87),
        ("facility:demo-jeju", "济州合成酒厂", "KR", 126.53, 33.49),
        ("facility:demo-mosel", "摩泽尔合成酒庄", "DE", 7.00, 50.10),
        ("facility:demo-martinique", "马提尼克合成酒厂", "FR", -61.07, 14.60),
        ("facility:demo-london", "伦敦合成蒸馏厂", "GB", -0.10, 51.50),
    ]

    entities: List[Dict[str, Any]] = []
    for fac_id, fac_name, cc, lon, lat in facilities:
        entities.append({
            "id": fac_id, "type": "facility", "canonical_name": fac_name, "country_code": cc,
            "status": "verified", "is_test_fixture": True,
            "names": [{"language": "zh", "name": fac_name, "name_type": "canonical"}],
            "claims": [{"field": "facility_type", "value": "distillery", "status": "verified",
                        "evidence": [{"source_id": "src:fixture-manual", "locator": "para:2"}]}],
            "geometry": {"type": "Point", "coordinates": [lon, lat],
                         "precision": "facility_exact", "source_id": "src:fixture-manual"},
        })

    for idx, (suffix, key, name, fac, cc, abv, cat, age) in enumerate(specs, start=1):
        pid = f"product:demo-{suffix}"
        claims = [
            {"id": f"claim:demo-{suffix}-abv", "field": "abv_percent", "value": abv, "unit": "%vol",
             "status": "verified",
             "evidence": [{"source_id": "src:fixture-manual", "locator": f"table:row{suffix}",
                           "excerpt": "合成夹具记录", "review_status": "accepted"}]},
            {"id": f"claim:demo-{suffix}-category", "field": "category", "value": cat,
             "status": "verified",
             "evidence": [{"source_id": "src:fixture-manual", "locator": f"table:row{suffix}"}]},
            {"id": f"claim:demo-{suffix}-country", "field": "country_code", "value": cc,
             "status": "verified",
             "evidence": [{"source_id": "src:fixture-manual", "locator": f"table:row{suffix}"}]},
        ]
        if age is not None:
            claims.append({"id": f"claim:demo-{suffix}-age", "field": "age_years", "value": age,
                           "unit": "year", "status": "verified",
                           "evidence": [{"source_id": "src:fixture-manual",
                                         "locator": f"table:row{suffix}"}]})
        entities.append({
            "id": pid, "type": "product", "canonical_name": name, "country_code": cc,
            "status": "verified", "is_test_fixture": True,
            "names": [{"language": "zh", "name": name, "name_type": "canonical"},
                      {"language": "en", "name": key.replace("-", " "), "name_type": "alias"}],
            "claims": claims,
            "relations": [
                {"predicate": "produced_at", "object_id": fac,
                 "claim_id": f"claim:demo-{suffix}-country"},
                {"predicate": "protected_region", "object_id": fac,
                 "claim_id": f"claim:demo-{suffix}-category"},
            ],
            "geometry": {"type": "Point",
                         "coordinates": next([lon, lat] for fid, _, _, lon, lat in facilities if fid == fac),
                         "precision": "facility_exact", "source_id": "src:fixture-manual"},
            "external_ids": [{"namespace": "fixture", "external_key": key}],
        })

    return {"source_key": "demo-fixture", "schema_version": SCHEMA_VERSION,
            "sources": sources, "entities": entities}


def inject_defects(conn: sqlite3.Connection) -> List[str]:
    """审计演练：写入 4 类典型缺陷，用来证明审计确实在工作。"""
    ts = now_iso()
    conn.execute("INSERT OR REPLACE INTO entity(id, type, canonical_name, country_code, status, "
                 "is_test_fixture, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
                 ("product:demo-defect-abv", "product", "越界酒精度样例", "FR", "pending", 1, ts, ts))
    conn.execute("INSERT OR REPLACE INTO claim(id, entity_id, field, value_json, unit, status) "
                 "VALUES(?,?,?,?,?,?)",
                 ("claim:demo-defect-abv", "product:demo-defect-abv", "abv_percent", "130.0",
                  "%vol", "pending"))
    conn.execute("INSERT OR REPLACE INTO geometry(entity_id, geometry_type, geojson, lon, lat, "
                 "precision, crs) VALUES(?,?,?,?,?,?,?)",
                 ("product:demo-defect-abv", "Point", '{"type":"Point","coordinates":[0.0,0.0]}',
                  0.0, 0.0, "unknown", "EPSG:4326"))
    conn.execute("INSERT OR REPLACE INTO claim(id, entity_id, field, value_json, unit, status) "
                 "VALUES(?,?,?,?,?,?)",
                 ("claim:demo-defect-noev", "product:demo-01", "cask_type", '"ex-bourbon"',
                  None, "verified"))
    conn.execute("INSERT OR REPLACE INTO claim_evidence(claim_id, source_id, source_locator, "
                 "excerpt, review_status) VALUES(?,?,?,?,?)",
                 ("claim:demo-defect-noev", "src:missing-source", "p.99", None, "pending"))
    conn.execute("INSERT OR REPLACE INTO entity(id, type, canonical_name, country_code, status, "
                 "is_test_fixture, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
                 ("product:demo-duplicate", "product", "单一麦芽样例 A", "GB", "pending", 1, ts, ts))
    conn.commit()
    return ["abv_out_of_range", "zero_coordinate", "claim_without_evidence",
            "unresolved_evidence_ref", "duplicate_name"]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SpiritAtlas 数据与查询引擎")
    parser.add_argument("--db", default="atlas.db", help="SQLite 数据库路径")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="建库建表")

    p_imp = sub.add_parser("import", help="导入结构化载荷")
    p_imp.add_argument("payload")
    grp = p_imp.add_mutually_exclusive_group()
    grp.add_argument("--preview", action="store_true")
    grp.add_argument("--commit", action="store_true")

    p_search = sub.add_parser("search", help="检索实体")
    p_search.add_argument("query")
    p_search.add_argument("--types", default="")
    p_search.add_argument("--country")
    p_search.add_argument("--limit", type=int, default=20)

    p_ent = sub.add_parser("entity", help="读取实体档案")
    p_ent.add_argument("entity_id")
    p_ent.add_argument("--predicates", default="")

    p_sp = sub.add_parser("spatial", help="视野或邻近查询")
    p_sp.add_argument("--bbox")
    p_sp.add_argument("--near")
    p_sp.add_argument("--radius", type=float, default=200.0)
    p_sp.add_argument("--include-regions", action="store_true")
    p_sp.add_argument("--limit", type=int, default=200)

    p_cmp = sub.add_parser("compare", help="字段比较")
    p_cmp.add_argument("entity_ids", nargs="+")
    p_cmp.add_argument("--fields", default="")

    p_agg = sub.add_parser("aggregate", help="确定性统计")
    p_agg.add_argument("--group-by", default="country_code")
    p_agg.add_argument("--type")
    p_agg.add_argument("--country")
    p_agg.add_argument("--include-fixtures", action="store_true")

    p_ev = sub.add_parser("evidence", help="证据链追溯")
    p_ev.add_argument("--claim", action="append", default=[])
    p_ev.add_argument("--source", action="append", default=[])

    sub.add_parser("audit", help="数据质量审计")

    p_exp = sub.add_parser("export", help="导出 GeoJSON / CSV")
    p_exp.add_argument("format", choices=["geojson", "csv"])
    p_exp.add_argument("--out")

    sub.add_parser("demo", help="夹具演示：导入 + 全链路查询 + 审计演练")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    db_path = os.path.abspath(args.db)

    if args.command == "demo":
        return run_demo(db_path)

    if args.command == "init":
        print(dumps(db_init(db_path)))
        return 0

    if not os.path.exists(db_path):
        print(dumps({"error": "db_not_found", "db": db_path, "hint": "先执行 init"}))
        return 2

    conn = connect(db_path)
    try:
        if args.command == "import":
            with open(args.payload, encoding="utf-8") as fh:
                payload = json.load(fh)
            mode = "commit" if args.commit else "preview"
            print(dumps(import_payload(conn, payload, mode)))
            return 0

        if args.command == "search":
            types = [t for t in args.types.split(",") if t] or None
            filters = {"country_code": args.country} if args.country else {}
            print(dumps(db_search(conn, args.query, types, filters, args.limit)))
            return 0

        if args.command == "entity":
            preds = [p for p in args.predicates.split(",") if p] or None
            result = db_entity(conn, args.entity_id, preds)
            print(dumps(result))
            return 0 if "error" not in result else 1

        if args.command == "spatial":
            bbox = [float(v) for v in args.bbox.split(",")] if args.bbox else None
            result = db_spatial(conn, bbox, args.near, args.radius, args.include_regions, args.limit)
            print(dumps(result))
            return 0 if "error" not in result else 1

        if args.command == "compare":
            fields = [f for f in args.fields.split(",") if f] or None
            result = db_compare(conn, args.entity_ids, fields)
            print(dumps(result))
            return 0 if "error" not in result else 1

        if args.command == "aggregate":
            filters = {}
            if args.type:
                filters["type"] = args.type
            if args.country:
                filters["country_code"] = args.country
            print(dumps(db_aggregate(conn, args.group_by, filters, args.include_fixtures)))
            return 0

        if args.command == "evidence":
            result = db_evidence(conn, args.claim, args.source)
            print(dumps(result))
            return 0 if "error" not in result else 1

        if args.command == "audit":
            report = db_audit(conn)
            print(dumps(report))
            return 0 if report["ok"] else 1

        if args.command == "export":
            result = db_export(conn, args.format)
            if args.format == "csv":
                text = csv_text(result["rows"])
            else:
                text = json.dumps(result, ensure_ascii=False, indent=2)
            if args.out:
                with open(args.out, "w", encoding="utf-8") as fh:
                    fh.write(text)
                print(dumps({"written": os.path.abspath(args.out),
                             "bytes": len(text.encode("utf-8")),
                             "dataset_revision": result["dataset_revision"]}))
            else:
                print(text)
            return 0
    finally:
        conn.close()

    return 2


def run_demo(db_path: str) -> int:
    if os.path.exists(db_path):
        os.remove(db_path)
    print("== 1. 建库 ==")
    print(dumps(db_init(db_path)))

    conn = connect(db_path)
    try:
        payload = demo_payload()
        print("\n== 2. 导入预览 ==")
        prev = import_payload(conn, payload, "preview")
        print(dumps({k: prev[k] for k in
                     ("status", "batch_id", "new_entities", "new_claims", "new_geometries",
                      "duplicate_candidates")}))

        print("\n== 3. 提交（事务写入）==")
        commit = import_payload(conn, payload, "commit")
        print(dumps({"status": commit["status"], "counts": commit.get("counts"),
                     "dataset_revision": commit.get("dataset_revision")}))

        print("\n== 4. 幂等复提 ==")
        again = import_payload(conn, payload, "commit")
        print(dumps({"status": again["status"], "reason": again.get("reason")}))

        print("\n== 5. 中文/英文/别名检索 ==")
        for q in ("单一麦芽", "demo", "纯米吟酿"):
            res = db_search(conn, q, None, {}, 5)
            print(f"  查询 {q!r} 命中 {res['returned']} 条: "
                  + ", ".join(f"{d['entity_id']}({d['match']},{d['score']})" for d in res["data"]))

        print("\n== 6. 实体档案（断言 + 证据 + 关系）==")
        ent = db_entity(conn, "product:demo-01")
        print(dumps({"entity": ent["entity"]["canonical_name"],
                     "claims": [{c["field"]: c["value"], "status": c["status"],
                                 "evidence": len(c["evidence"])} for c in ent["claims"]],
                     "relations": ent["relations"]}))

        print("\n== 7. 视野查询（西欧 bbox，含反经线拆分逻辑）==")
        sp = db_spatial(conn, [-10, 35, 30, 60])
        print(dumps({"returned": sp["returned"], "excluded": sp["excluded_non_point_geometries"],
                     "ids": [d["entity_id"] for d in sp["data"][:6]]}))

        print("\n== 8. 邻近查询（以干邑厂为参照 500km）==")
        near = db_spatial(conn, None, "facility:demo-cognac", 500.0)
        print(dumps({"returned": near["returned"],
                     "data": [{"id": d["entity_id"], "km": d["distance_km"],
                               "precision": d["precision"]} for d in near["data"][:5]]}))

        print("\n== 9. 字段比较（缺值留空）==")
        cmp_ = db_compare(conn, ["product:demo-01", "product:demo-02", "product:demo-07"])
        print(dumps({"fields": cmp_["fields"], "missing_cells": len(cmp_["missing_cells"]),
                     "missing_ratio": cmp_["missing_ratio"],
                     "abv": cmp_["matrix"]["abv_percent"],
                     "age_years": cmp_["matrix"]["age_years"]}))

        print("\n== 10. 确定性统计（带分母与覆盖率）==")
        agg = db_aggregate(conn, "country_code", {}, include_fixtures=True)
        print(dumps({"rows": agg["rows"], "denominator": agg["denominator"],
                     "coverage": agg["coverage"]}))

        print("\n== 11. 证据链追溯 ==")
        ev = db_evidence(conn, ["claim:demo-01-abv"], ["src:fixture-manual"])
        print(dumps({"claim": ev["claims"][0]["claim_id"],
                     "locator": ev["claims"][0]["evidence"][0]["locator"],
                     "source_license": ev["claims"][0]["evidence"][0]["source"]["license"],
                     "source_claims": ev["sources"][0]["claims_using_source"]}))

        print("\n== 12. 注入典型缺陷后审计 ==")
        injected = inject_defects(conn)
        audit = db_audit(conn)
        found = sorted({f["kind"] for f in audit["findings"]})
        print(dumps({"injected": injected, "detected": found,
                     "error_count": audit["error_count"],
                     "warning_count": audit["warning_count"],
                     "ok": audit["ok"],
                     "coverage": audit["coverage"]}))
        missed = sorted(set(injected) - set(found))
        print(f"  缺陷检出: {len(set(injected) & set(found))}/{len(set(injected))}，漏检: {missed}")

        print("\n== 13. 导出 ==")
        geo = db_export(conn, "geojson")
        csv_ = db_export(conn, "csv")
        print(dumps({"geojson_features": len(geo["features"]), "csv_rows": len(csv_["rows"]),
                     "dataset_revision": geo["dataset_revision"]}))
        return 0 if not missed else 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
