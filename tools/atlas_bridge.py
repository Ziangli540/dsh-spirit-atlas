"""把 atlas_ingest.py 产出的引擎载荷转换成 @local/dsh-spirit-atlas 插件的数据契约。

两条链路各自定义了自己的 schema_version=1，但字段组织不同：
  引擎载荷：扁平 sources + entities，断言与证据嵌在 entity.claims[].evidence[] 里，几何挂在 entity.geometry
  插件载荷：sources/entities/names/claims/evidence/geometries/relations/place_links 八个顶层数组，全部扁平

不转换直接送进 atlas_import，断言与证据会被静默丢弃（预览显示 claims: 0，can_commit 仍为 true）。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List

PLUGIN_ENTITY_TYPES = {
    "category", "place", "region", "facility", "brand",
    "product", "product_variant", "concept",
}

PLUGIN_PREDICATES = {
    "produced_at", "blended_at", "aged_at", "bottled_at", "ingredient_origin",
    "brand_origin", "headquarters_at", "located_in", "protected_region", "has_variant",
}


def _sid(source: Dict[str, Any], fallback: str = "src:unknown") -> str:
    return source.get("source_id") or source.get("id") or fallback


def convert(engine: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "sources": [],
        "entities": [],
        "names": [],
        "claims": [],
        "evidence": [],
        "geometries": [],
        "relations": [],
        "place_links": [],
    }
    report = {
        "entities_in": 0, "entities_out": 0, "entities_rejected": [],
        "claims_in": 0, "claims_out": 0, "claims_rejected": [],
        "evidence_in": 0, "evidence_out": 0,
        "geometries_out": 0, "relations_in": 0, "relations_out": 0,
        "relations_rejected": [],
    }

    for source in engine.get("sources") or []:
        record = {k: source.get(k) for k in
                  ("url", "title", "publisher", "license", "reuse_policy", "retrieved_at")}
        record["source_id"] = _sid(source)
        out["sources"].append(record)

    known_sources = {s["source_id"] for s in out["sources"]}

    for entity in engine.get("entities") or []:
        report["entities_in"] += 1
        etype = entity.get("type")
        if etype not in PLUGIN_ENTITY_TYPES:
            report["entities_rejected"].append([entity.get("id"), f"type 不在契约内: {etype}"])
            continue

        eid = entity["id"]
        record = {
            "id": eid,
            "type": etype,
            "canonical_name": entity["canonical_name"],
            "status": entity.get("status") or "pending",
            "country_code": entity.get("country_code"),
            "is_test_fixture": bool(entity.get("is_test_fixture")),
        }
        if entity.get("external_ids"):
            record["external_ids"] = entity["external_ids"]
        out["entities"].append(record)
        report["entities_out"] += 1

        for name in entity.get("names") or []:
            out["names"].append({
                "entity_id": eid,
                "language": name.get("language") or "und",
                "name": name.get("name"),
                "name_type": name.get("name_type") or "canonical",
                "source_id": name.get("source_id"),
            })

        geom = entity.get("geometry")
        if isinstance(geom, dict) and geom.get("coordinates"):
            gid = f"geom:{eid}"
            out["geometries"].append({
                "geometry_id": gid,
                "geojson": {"type": geom.get("type") or "Point", "coordinates": geom["coordinates"]},
                "precision": geom.get("precision") or "unknown",
                "source_id": geom.get("source_id"),
                "observed_at": geom.get("observed_at"),
            })
            out["place_links"].append({"entity_id": eid, "geometry_id": gid})
            report["geometries_out"] += 1

        for claim in entity.get("claims") or []:
            report["claims_in"] += 1
            cid = claim.get("id") or claim.get("claim_id")
            if not cid:
                report["claims_rejected"].append([eid, "断言缺少 id"])
                continue
            out["claims"].append({
                "claim_id": cid,
                "entity_id": eid,
                "field": claim.get("field"),
                "value": claim.get("value"),
                "unit": claim.get("unit"),
                "status": claim.get("status") or "pending",
            })
            report["claims_out"] += 1

            for index, evidence in enumerate(claim.get("evidence") or []):
                report["evidence_in"] += 1
                src = evidence.get("source_id")
                if src not in known_sources:
                    continue
                out["evidence"].append({
                    "evidence_id": f"ev:{cid}:{index}",
                    "claim_id": cid,
                    "source_id": src,
                    "locator": evidence.get("locator") or "locator:unknown",
                    "excerpt": evidence.get("excerpt"),
                    "review_status": evidence.get("review_status") or "pending",
                })
                report["evidence_out"] += 1

        for relation in entity.get("relations") or []:
            report["relations_in"] += 1
            predicate = relation.get("predicate")
            if predicate not in PLUGIN_PREDICATES:
                report["relations_rejected"].append([eid, f"谓词不在契约内: {predicate}"])
                continue
            out["relations"].append({
                "relation_id": relation.get("relation_id") or f"rel:{eid}:{predicate}",
                "subject_id": relation.get("subject_id") or eid,
                "predicate": predicate,
                "object_id": relation.get("object_id"),
                "claim_id": relation.get("claim_id"),
                "valid_from": relation.get("valid_from"),
                "valid_to": relation.get("valid_to"),
            })
            report["relations_out"] += 1

    # 关系两端必须是已登记实体，否则插件侧整批事务失败
    ids = {e["id"] for e in out["entities"]}
    kept = []
    for relation in out["relations"]:
        if relation["subject_id"] in ids and relation["object_id"] in ids:
            kept.append(relation)
        else:
            report["relations_rejected"].append(
                [relation["relation_id"], "关系端点未登记，已剔除"])
    report["relations_out"] = len(kept)
    out["relations"] = kept

    return {"payload": out, "report": report}


def main() -> int:
    parser = argparse.ArgumentParser(description="引擎载荷 → 插件数据契约")
    parser.add_argument("payload", help="atlas_ingest.py 产出的引擎载荷 JSON")
    parser.add_argument("--out", required=True, help="转换后的插件载荷路径")
    parser.add_argument("--report", help="转换报告路径")
    args = parser.parse_args()

    engine = json.loads(Path(args.payload).read_text(encoding="utf-8"))
    if engine.get("schema_version") != 1:
        raise SystemExit(f"引擎载荷 schema_version 不是 1: {engine.get('schema_version')}")

    converted = convert(engine)
    Path(args.out).write_text(
        json.dumps(converted["payload"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    report = converted["report"]
    if args.report:
        Path(args.report).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
