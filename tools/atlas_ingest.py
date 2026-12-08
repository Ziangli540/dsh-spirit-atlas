#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SpiritAtlas 真实数据接入
========================

两条通路，都是真实来源，不造数据：

1. `wikipedia`（默认）：Wikipedia 分类成员 → 条目对应的 Wikibase 实体 → 断言。
   走 MediaWiki Action API，不经过 SPARQL 端点（当前 WDQS 处于限流期）。
2. `sparql`：直连 Wikidata Query Service，端点正常时一次拿完，速度快。

口径（与规范一致）：
* 来源登记 CC0-1.0 / CC BY-SA（维基百科分类页），每条断言带 `Q123#P625` 形式的 locator，
  可回到具体语句。
* 断言状态一律 `pending`：CC0 只代表可自由使用，不代表内容正确，人工核实前不标 verified。
* 坐标标 `address_approx`：来自各来源汇编，不是实测点位；没有坐标就不写几何，不补 0,0。
* 只取分类、国家、成立年份、官方网站、简介五类字段，其余留空。

用法：
    python atlas_ingest.py --fetch --dump data/wikidata_sample.json
    python atlas_ingest.py --db out_atlas/real.db --payload data/wikidata_sample.json --commit
    python atlas_ingest.py --source sparql --fetch --limit 40 --dump data/x.json

依赖：标准库 urllib
"""

from __future__ import annotations

import argparse
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

WIKI_API = "https://en.wikipedia.org/w/api.php"
WD_API = "https://www.wikidata.org/w/api.php"
SPARQL_ENDPOINT = "https://query.wikidata.org/sparql"
USER_AGENT = "SpiritAtlasLocal/0.1 (offline research prototype; python-urllib)"
SOURCE_ID = "src:wikidata"
SOURCE_URL = "https://www.wikidata.org"
CTX = ssl.create_default_context()

# 已用 wbsearchentities 核对过的类目
CLASS_LABELS = {"Q281": "whisky", "Q284": "cognac", "Q170219": "sake",
                "Q1251750": "distillery", "Q17376095": "brewery"}

DEFAULT_CATEGORIES = [
    ("Category:Distilleries in Scotland", "facility", "distillery"),
    ("Category:Sake breweries", "facility", "sake brewery"),
    ("Category:Cognac", "product", "cognac"),
    ("Category:Whisky", "product", "whisky"),
]


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

def http_json(url: str, params: Optional[Dict[str, Any]] = None,
              timeout: int = 60, attempt: int = 3) -> Dict[str, Any]:
    if params:
        url = url + "?" + urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/json"})
    last: Optional[Exception] = None
    for i in range(attempt):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=CTX) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code in (429, 500, 502, 503, 504) and i < attempt - 1:
                time.sleep(2 * (i + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError) as exc:
            last = exc
            if i < attempt - 1:
                time.sleep(2 * (i + 1))
                continue
            raise
    raise RuntimeError(f"HTTP 失败: {last!r}")


# ---------------------------------------------------------------------------
# 通路一：Wikipedia 分类 → Wikibase 实体
# ---------------------------------------------------------------------------

def category_members(category: str, limit: int = 60) -> List[str]:
    data = http_json(WIKI_API, {
        "action": "query", "list": "categorymembers", "cmtitle": category,
        "cmlimit": min(limit, 500), "cmtype": "page", "format": "json",
    })
    return [m["title"] for m in data.get("query", {}).get("categorymembers", [])
            if m.get("ns") == 0]


def titles_to_qids(titles: Iterable[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    titles = list(titles)
    for i in range(0, len(titles), 50):
        chunk = titles[i:i + 50]
        data = http_json(WIKI_API, {
            "action": "query", "titles": "|".join(chunk), "prop": "pageprops",
            "ppprop": "wikibase_item", "redirects": 1, "format": "json",
        })
        for page in data.get("query", {}).get("pages", {}).values():
            qid = page.get("pageprops", {}).get("wikibase_item")
            if qid:
                out[page["title"]] = qid
    return out


def get_entities(qids: Iterable[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    qids = [q for q in dict.fromkeys(qids)]
    for i in range(0, len(qids), 45):
        chunk = qids[i:i + 45]
        data = http_json(WD_API, {
            "action": "wbgetentities", "ids": "|".join(chunk),
            "props": "labels|descriptions|claims", "languages": "en|zh",
            "format": "json",
        })
        out.update(data.get("entities", {}))
        time.sleep(0.3)
    return out


def claim_value(entity: Dict[str, Any], prop: str) -> List[Any]:
    vals = []
    for claim in entity.get("claims", {}).get(prop, []):
        snak = claim.get("mainsnak", {})
        if snak.get("snaktype") != "value":
            continue
        val = snak.get("datavalue", {}).get("value")
        vals.append(val)
    return vals


def year_of(value: str) -> Optional[int]:
    m = re.match(r"[+-]?(\d{4})", str(value or ""))
    return int(m.group(1)) if m else None


def build_payload_from_entities(entities: Dict[str, Any],
                                category_hint: Dict[str, Tuple[str, str]]) -> Dict[str, Any]:
    """category_hint: qid -> (entity_type, category_label)。"""
    # 先收集国家，批量取 ISO 代码
    country_qids = set()
    for ent in entities.values():
        for c in claim_value(ent, "P17"):
            if isinstance(c, dict) and c.get("id"):
                country_qids.add(c["id"])
    country_iso: Dict[str, str] = {}
    if country_qids:
        countries = get_entities(sorted(country_qids))
        for qid, ent in countries.items():
            iso = claim_value(ent, "P297")
            if iso:
                country_iso[qid] = str(iso[0]).upper()

    out_entities: List[Dict[str, Any]] = []
    for qid, ent in entities.items():
        if not qid.startswith("Q"):
            continue
        labels = ent.get("labels", {})
        name_en = labels.get("en", {}).get("value")
        name_zh = labels.get("zh", {}).get("value")
        desc = (ent.get("descriptions", {}).get("en", {}).get("value")
                or ent.get("descriptions", {}).get("zh", {}).get("value") or "")
        if not name_en and not name_zh:
            continue
        kind, category = category_hint.get(qid, ("product", "spirit"))
        eid = f"wd:{qid}"

        names = []
        if name_en:
            names.append({"language": "en", "name": name_en, "name_type": "canonical",
                          "source_id": SOURCE_ID})
        if name_zh:
            names.append({"language": "zh", "name": name_zh, "name_type": "alias",
                          "source_id": SOURCE_ID})

        claims: List[Dict[str, Any]] = []

        def add(field: str, value: Any, prop: str, unit: Optional[str] = None) -> None:
            claims.append({
                "id": f"claim:{qid}:{field}:{prop}", "field": field, "value": value,
                "unit": unit, "status": "pending",
                "evidence": [{"source_id": SOURCE_ID, "locator": f"{qid}#{prop}",
                              "excerpt": f"{name_en or qid} · {prop}",
                              "review_status": "pending"}],
            })

        add("category", category, "P31")
        if desc:
            add("description", desc, "P31")

        country_code = None
        for c in claim_value(ent, "P17"):
            if isinstance(c, dict) and c.get("id") in country_iso:
                country_code = country_iso[c["id"]]
                add("country_code", country_code, "P17")
                break

        for inc in claim_value(ent, "P571"):
            yr = year_of(inc.get("time") if isinstance(inc, dict) else inc)
            if yr:
                add("inception_year", yr, "P571", "year")
                break

        for site in claim_value(ent, "P856"):
            if isinstance(site, str) and site.startswith("http"):
                add("official_website", site, "P856")
                break

        geometry = None
        for coord in claim_value(ent, "P625"):
            if not isinstance(coord, dict):
                continue
            lon, lat = coord.get("longitude"), coord.get("latitude")
            if lon is None or lat is None:
                continue
            if abs(lon) < 1e-9 and abs(lat) < 1e-9:
                continue
            if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                continue
            geometry = {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)],
                        "precision": "address_approx", "source_id": SOURCE_ID,
                        "observed_at": now_iso()}
            add("coordinate_source", coord.get("globe", "earth"), "P625")
            break

        record: Dict[str, Any] = {
            "id": eid, "type": kind,
            "canonical_name": name_zh or name_en,
            "country_code": country_code,
            "status": "pending", "is_test_fixture": False,
            "names": names, "claims": claims, "relations": [],
            "external_ids": [{"namespace": "wikidata", "external_key": qid},
                             {"namespace": "enwiki", "external_key": name_en or qid}],
        }
        if geometry:
            record["geometry"] = geometry
        out_entities.append(record)

    return {
        "source_key": "wikidata-via-wikipedia",
        "schema_version": 1,
        "sources": [{
            "id": SOURCE_ID, "url": SOURCE_URL,
            "title": "Wikidata 结构化知识库（经 Wikipedia 分类定位）",
            "publisher": "Wikimedia Foundation", "retrieved_at": now_iso(),
            "license": "CC0-1.0",
            "reuse_policy": "CC0 可再分发；内容正确性不随许可保证，逐条待人工核验",
        }],
        "entities": sorted(out_entities, key=lambda e: e["id"]),
    }


def fetch_via_wikipedia(categories: List[Tuple[str, str, str]], per_cat: int) -> Dict[str, Any]:
    hint: Dict[str, Tuple[str, str]] = {}
    all_qids: List[str] = []
    for category, kind, label in categories:
        try:
            titles = category_members(category, per_cat)
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] {category} 取成员失败: {exc!r}", file=sys.stderr)
            continue
        mapping = titles_to_qids(titles)
        print(f"[fetch] {category:<42} {len(titles):>3} 页 / {len(mapping):>3} 条实体",
              file=sys.stderr)
        for title, qid in mapping.items():
            hint[qid] = (kind, label)
            all_qids.append(qid)
        time.sleep(0.3)
    entities = get_entities(all_qids)
    print(f"[fetch] 实体详情 {len(entities)} 条", file=sys.stderr)
    return build_payload_from_entities(entities, hint)


# ---------------------------------------------------------------------------
# 通路二：SPARQL（端点正常时可用）
# ---------------------------------------------------------------------------

SPARQL_TEMPLATE = """SELECT ?item ?itemLabel ?itemDescription ?coord ?countryCode ?inception ?website ?class ?classLabel WHERE {{
  VALUES ?class {{ wd:{class_qid} }}
  ?item wdt:P31 ?class .
  OPTIONAL {{ ?item wdt:P625 ?coord . }}
  OPTIONAL {{ ?item wdt:P17 ?country . OPTIONAL {{ ?country wdt:P297 ?countryCode . }} }}
  OPTIONAL {{ ?item wdt:P571 ?inception . }}
  OPTIONAL {{ ?item wdt:P856 ?website . }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "zh,en". }}
}}
LIMIT {limit}"""

POINT_RE = re.compile(r"Point\(\s*(-?[\d.]+)\s+(-?[\d.]+)\s*\)")


def fetch_via_sparql(class_qid: str, limit: int) -> List[Dict[str, Any]]:
    query = SPARQL_TEMPLATE.format(class_qid=class_qid, limit=limit)
    url = SPARQL_ENDPOINT + "?" + urllib.parse.urlencode({"query": query, "format": "json"})
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/sparql-results+json"})
    with urllib.request.urlopen(req, timeout=90, context=CTX) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data.get("results", {}).get("bindings", [])


def build_payload_from_rows(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    entities: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        qid = row["item"]["value"].rsplit("/", 1)[-1]
        cqid = row.get("class", {}).get("value", "").rsplit("/", 1)[-1]
        cls = CLASS_LABELS.get(cqid, "spirit")
        kind = "facility" if cls in ("distillery", "brewery") else "product"
        label = row.get("itemLabel", {}).get("value", qid)
        ent = entities.setdefault(f"wd:{qid}", {
            "id": f"wd:{qid}", "type": kind, "canonical_name": label,
            "status": "pending", "is_test_fixture": False,
            "names": [{"language": "en", "name": label, "name_type": "canonical",
                       "source_id": SOURCE_ID}],
            "claims": [], "relations": [],
            "external_ids": [{"namespace": "wikidata", "external_key": qid}],
        })

        def add(field: str, value: Any, prop: str, unit: Optional[str] = None) -> None:
            if any(c["field"] == field for c in ent["claims"]):
                return
            ent["claims"].append({
                "id": f"claim:{qid}:{field}:{prop}", "field": field, "value": value,
                "unit": unit, "status": "pending",
                "evidence": [{"source_id": SOURCE_ID, "locator": f"{qid}#{prop}",
                              "excerpt": f"{label} · {prop}", "review_status": "pending"}],
            })

        add("category", cls, "P31")
        if row.get("countryCode"):
            cc = row["countryCode"]["value"].upper()
            ent["country_code"] = cc
            add("country_code", cc, "P17")
        if row.get("inception"):
            yr = year_of(row["inception"]["value"])
            if yr:
                add("inception_year", yr, "P571", "year")
        if row.get("website"):
            add("official_website", row["website"]["value"], "P856")
        desc = row.get("itemDescription", {}).get("value")
        if desc:
            add("description", desc, "P31")
        m = POINT_RE.search(row.get("coord", {}).get("value", ""))
        if m and "geometry" not in ent:
            lon, lat = float(m.group(1)), float(m.group(2))
            if not (abs(lon) < 1e-9 and abs(lat) < 1e-9):
                ent["geometry"] = {"type": "Point", "coordinates": [lon, lat],
                                   "precision": "address_approx", "source_id": SOURCE_ID,
                                   "observed_at": now_iso()}
    return {"source_key": "wikidata-sparql", "schema_version": 1,
            "sources": [{"id": SOURCE_ID, "url": SOURCE_URL,
                         "title": "Wikidata Query Service", "publisher": "Wikimedia Foundation",
                         "retrieved_at": now_iso(), "license": "CC0-1.0",
                         "reuse_policy": "CC0 可再分发；逐条待人工核验"}],
            "entities": sorted(entities.values(), key=lambda e: e["id"])}


# ---------------------------------------------------------------------------
# 通路三：Open Brewery DB 的公开 CSV（GitHub 仓库，MIT）
# ---------------------------------------------------------------------------

# 覆盖 Open Brewery DB 数据集里的全部 23 个国家（键为 CSV 中 country 字段的小写形式）
COUNTRY_ISO = {
    "australia": "AU", "austria": "AT", "belgium": "BE", "canada": "CA",
    "england": "GB", "scotland": "GB", "wales": "GB", "northern ireland": "GB",
    "united kingdom": "GB", "isle-of-man": "IM", "isle of man": "IM",
    "finland": "FI", "france": "FR", "germany": "DE", "ireland": "IE",
    "italy": "IT", "japan": "JP", "netherlands": "NL", "new-zealand": "NZ",
    "new zealand": "NZ", "poland": "PL", "portugal": "PT", "singapore": "SG",
    "south-africa": "ZA", "south africa": "ZA", "south-korea": "KR",
    "south korea": "KR", "sweden": "SE", "ukraine": "UA", "united-states": "US",
    "united states": "US", "china": "CN",
}

# 明显异常的坐标（例如数据集里一条纬度 -86.8 的记录）不计入地图样本，
# 但原始 CSV 不改动，审计仍能看到被排除的数量。
LAT_LIMIT = 78.0

# 大洲归属与抽样配额：欧洲国家最多，不设配额会压满整张地图
CONTINENT = {
    "IE": "EU", "GB": "EU", "PT": "EU", "DE": "EU", "NL": "EU", "BE": "EU",
    "FR": "EU", "IT": "EU", "AT": "EU", "PL": "EU", "FI": "EU", "SE": "EU",
    "UA": "EU", "IM": "EU",
    "US": "NA", "CA": "NA", "MX": "NA",
    "JP": "AS", "KR": "AS", "SG": "AS", "CN": "AS",
    "AU": "OC", "NZ": "OC",
    "ZA": "AF",
    "BR": "SA", "AR": "SA", "CL": "SA",
}
PER_COUNTRY_BY_CONTINENT = {"EU": 3, "NA": 6, "AS": 6, "OC": 6, "AF": 6,
                            "SA": 6, "OT": 4}

OBDB_SOURCE = {
    "id": "src:obdb",
    "url": "https://github.com/openbrewerydb/openbrewerydb",
    "title": "Open Brewery DB 数据集（CSV 快照）",
    "publisher": "Open Brewery DB",
    "license": "MIT（仓库 LICENSE）；数据集独立条款以上游 README 为准",
    "reuse_policy": "仅本地原型演示使用；再分发前需按上游条款复核",
}


def load_obdb(directory: str, limit: Optional[int] = None) -> Dict[str, Any]:
    import csv as _csv

    entities: List[Dict[str, Any]] = []
    files = sorted(f for f in os.listdir(directory) if f.lower().endswith(".csv"))
    for fname in files:
        with open(os.path.join(directory, fname), encoding="utf-8-sig", newline="") as fh:
            for idx, row in enumerate(_csv.DictReader(fh)):
                if limit and len(entities) >= limit:
                    break
                name = (row.get("name") or "").strip()
                rid = (row.get("id") or "").strip()
                if not name or not rid:
                    continue
                eid = f"obdb:{rid}"
                claims: List[Dict[str, Any]] = []

                def add(field: str, value: Any, locator: str, unit: Optional[str] = None) -> None:
                    claims.append({
                        "id": f"claim:{rid}:{field}", "field": field, "value": value,
                        "unit": unit, "status": "pending",
                        "evidence": [{"source_id": OBDB_SOURCE["id"],
                                      "locator": f"{fname}#row{idx}{locator}",
                                      "excerpt": f"{name} · {field}",
                                      "review_status": "pending"}],
                    })

                btype = (row.get("brewery_type") or "").strip() or "unknown"
                add("category", "beer", "#brewery_type")
                add("brewery_type", btype, "#brewery_type")
                country_name = (row.get("country") or "").strip()
                cc = COUNTRY_ISO.get(country_name.lower())
                if cc:
                    add("country_code", cc, "#country")
                if country_name:
                    add("country_name", country_name, "#country")
                if (row.get("city") or "").strip():
                    add("city", row["city"].strip(), "#city")
                if (row.get("address_1") or "").strip():
                    add("address", row["address_1"].strip(), "#address_1")
                site = (row.get("website_url") or "").strip()
                if site.startswith("http"):
                    add("official_website", site, "#website_url")

                geo = None
                try:
                    lon = float(row.get("longitude") or "")
                    lat = float(row.get("latitude") or "")
                    if (abs(lon) > 1e-9 and abs(lat) > 1e-9
                            and -180 <= lon <= 180 and -90 <= lat <= 90):
                        geo = {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)],
                               "precision": "address_approx", "source_id": OBDB_SOURCE["id"],
                               "observed_at": now_iso()}
                except ValueError:
                    geo = None

                record: Dict[str, Any] = {
                    "id": eid, "type": "facility", "canonical_name": name,
                    "country_code": cc, "status": "pending", "is_test_fixture": False,
                    "names": [{"language": "en", "name": name, "name_type": "canonical",
                               "source_id": OBDB_SOURCE["id"]}],
                    "claims": claims, "relations": [],
                    "external_ids": [{"namespace": "openbrewerydb", "external_key": rid}],
                }
                if geo:
                    record["geometry"] = geo
                entities.append(record)

    return {"source_key": "openbrewerydb-csv", "schema_version": 1,
            "sources": [{**OBDB_SOURCE, "retrieved_at": now_iso()}],
            "entities": entities}


# ---------------------------------------------------------------------------
# 平衡采样：每个国家取同样多的条目，按经度均匀抽取
# ---------------------------------------------------------------------------

def load_obdb_balanced(csv_path: str, per_country: int = 8) -> Dict[str, Any]:
    """从完整 CSV 里按国家平衡抽样：每国至多 per_country 条，按经度均匀取点。

    目的不是覆盖全部数据，而是让地图上每个国家都有点、且分布均匀；
    抽样规则写在来源说明里，避免读者把样本当成全量。
    """
    import csv as _csv

    buckets: Dict[str, List[Dict[str, str]]] = {}
    skipped: Dict[str, int] = {}
    with open(csv_path, encoding="utf-8-sig", newline="") as fh:
        for row in _csv.DictReader(fh):
            try:
                lon = float(row.get("longitude") or "")
                lat = float(row.get("latitude") or "")
            except ValueError:
                continue
            if abs(lon) < 1e-9 and abs(lat) < 1e-9:
                continue
            if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                continue
            country = (row.get("country") or "").strip()
            if not country:
                continue
            if abs(lat) > LAT_LIMIT:
                skipped["implausible_lat"] = skipped.get("implausible_lat", 0) + 1
                continue
            buckets.setdefault(country, []).append(row)

    # 每国取固定条数（欧洲 3、其它洲 6），国国内按经度均匀取点：
    # 这样每个国家都在地图上有位置，又不会被某一国压满。
    entities: List[Dict[str, Any]] = []
    picked_stats: Dict[str, int] = {}
    for country, rows in sorted(buckets.items()):
        cc = COUNTRY_ISO.get(country.lower())
        cont = CONTINENT.get(cc or "", "OT")
        quota = PER_COUNTRY_BY_CONTINENT.get(cont, per_country)
        rows.sort(key=lambda r: float(r["longitude"]))
        n = len(rows)
        if n <= quota:
            picks = rows
        else:
            step = (n - 1) / (quota - 1)
            picks = [rows[int(round(i * step))] for i in range(quota)]
        picked_stats[country] = len(picks)
        for row in picks:

            name = (row.get("name") or "").strip()
            rid = (row.get("id") or "").strip()
            if not name or not rid:
                continue
            cc = COUNTRY_ISO.get(country.lower())
            lon = round(float(row["longitude"]), 6)
            lat = round(float(row["latitude"]), 6)
            claims = []

            def add(field: str, value: Any, locator: str, unit: Optional[str] = None) -> None:
                claims.append({
                    "id": f"claim:{rid}:{field}", "field": field, "value": value,
                    "unit": unit, "status": "pending",
                    "evidence": [{"source_id": OBDB_SOURCE["id"],
                                  "locator": f"breweries.csv#{rid}{locator}",
                                  "excerpt": f"{name} · {field}",
                                  "review_status": "pending"}],
                })

            add("category", "beer", "#brewery_type")
            add("brewery_type", (row.get("brewery_type") or "unknown").strip(), "#brewery_type")
            add("country_name", country, "#country")
            if cc:
                add("country_code", cc, "#country")
            if (row.get("city") or "").strip():
                add("city", row["city"].strip(), "#city")
            if (row.get("state_province") or "").strip():
                add("region", row["state_province"].strip(), "#state_province")
            site = (row.get("website_url") or "").strip()
            if site.startswith("http"):
                add("official_website", site, "#website_url")

            entities.append({
                "id": f"obdb:{rid}", "type": "facility", "canonical_name": name,
                "country_code": cc, "status": "pending", "is_test_fixture": False,
                "names": [{"language": "en", "name": name, "name_type": "canonical",
                           "source_id": OBDB_SOURCE["id"]}],
                "claims": claims, "relations": [],
                "external_ids": [{"namespace": "openbrewerydb", "external_key": rid}],
                "geometry": {"type": "Point", "coordinates": [lon, lat],
                             "precision": "address_approx",
                             "source_id": OBDB_SOURCE["id"], "observed_at": now_iso()},
            })

    source = {**OBDB_SOURCE,
              "title": "Open Brewery DB 平衡抽样（欧洲 3 条/国、其它洲 6 条/国，按经度均匀取点）",
              "reuse_policy": ("抽样自 openbrewerydb 完整 CSV；仅用于本地原型演示，"
                               "再分发前按上游条款复核")}
    return {"source_key": "openbrewerydb-balanced", "schema_version": 1,
            "sources": [{**source, "retrieved_at": now_iso()}],
            "entities": sorted(entities, key=lambda e: e["id"]),
            "sampling": {"per_country": per_country, "countries": len(picked_stats),
                         "picked": picked_stats, "skipped": skipped}}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="SpiritAtlas 真实数据接入")
    parser.add_argument("--source", choices=["wikipedia", "sparql"], default="wikipedia")
    parser.add_argument("--fetch", action="store_true")
    parser.add_argument("--payload")
    parser.add_argument("--dump")
    parser.add_argument("--db")
    parser.add_argument("--commit", action="store_true")
    parser.add_argument("--limit", type=int, default=40, help="每个分类取多少页/每条查询上限")
    parser.add_argument("--sparql-class", default="Q1251750")
    parser.add_argument("--obdb-dir", help="Open Brewery DB CSV 目录")
    parser.add_argument("--obdb-full", help="完整 breweries.csv 路径")
    parser.add_argument("--obdb-per-country", dest="per_country", type=int, default=8)
    parser.add_argument(
        "--target",
        choices=["engine", "plugin"],
        default="engine",
        help="engine 输出本引擎载荷（判据在 entities 内嵌 claims）；plugin 输出 DSH 插件契约（八个扁平顶层数组）",
    )
    args = parser.parse_args(argv)

    if args.payload:
        with open(args.payload, encoding="utf-8") as fh:
            payload = json.load(fh)
    elif args.obdb_dir:
        payload = load_obdb(args.obdb_dir, args.limit or None)
    elif args.obdb_full:
        payload = load_obdb_balanced(args.obdb_full, args.per_country)
    elif args.fetch:
        t0 = time.time()
        if args.source == "wikipedia":
            payload = fetch_via_wikipedia(DEFAULT_CATEGORIES, args.limit)
        else:
            rows = fetch_via_sparql(args.sparql_class, args.limit)
            payload = build_payload_from_rows(rows)
        ents = payload["entities"]
        print(json.dumps({
            "source": args.source,
            "entities": len(ents),
            "facilities": sum(1 for e in ents if e["type"] == "facility"),
            "products": sum(1 for e in ents if e["type"] == "product"),
            "with_geometry": sum(1 for e in ents if e.get("geometry")),
            "claims": sum(len(e["claims"]) for e in ents),
            "elapsed_s": round(time.time() - t0, 1),
        }, ensure_ascii=False, indent=2))
    else:
        parser.error("需要 --fetch 或 --payload")
        return 2

    if args.target == "plugin":
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from atlas_bridge import convert as to_plugin_payload
        converted = to_plugin_payload(payload)
        payload = converted["payload"]
        print(json.dumps(converted["report"], ensure_ascii=False, indent=2))

    if args.dump:
        os.makedirs(os.path.dirname(os.path.abspath(args.dump)) or ".", exist_ok=True)
        with open(args.dump, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        print("dumped:", os.path.abspath(args.dump))

    if args.db and args.target == "plugin":
        parser.error("--db 是引擎的 sqlite 目标；plugin 形态请用 --dump 导出后再交给 atlas_import")
        return 2

    if args.db:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import spirit_atlas as atlas
        atlas.db_init(args.db)
        conn = atlas.connect(args.db)
        try:
            preview = atlas.import_payload(conn, payload, "preview")
            print(json.dumps({k: (len(preview[k]) if isinstance(preview[k], list) else preview[k])
                              for k in ("status", "new_entities", "existing_entities",
                                        "duplicate_candidates", "new_claims", "new_geometries")},
                             ensure_ascii=False, indent=2))
            if args.commit:
                result = atlas.import_payload(conn, payload, "commit")
                print(json.dumps({"status": result["status"], "counts": result.get("counts"),
                                  "dataset_revision": result.get("dataset_revision")},
                                 ensure_ascii=False, indent=2))
        finally:
            conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
