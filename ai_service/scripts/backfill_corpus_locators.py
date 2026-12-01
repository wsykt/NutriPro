# -*- coding: utf-8 -*-
"""批量回填知识库语料中可确定性解析的来源 locator。

范围（仅这三类，不触碰需要人工补段落锚点的记录）：
  1) pmid_doi   : document_id 内嵌 PMID / DOI 的 1047 条
  2) templates  : kb_templates 的 1444 条，生成 template:<card_id>@<version>
  3) food       : kb_food 的 1561 条，补 source_table_row（按食物名）

硬约束：
  - 只写能从记录自身确定性推出的值；解析不出、有歧义、一对多冲突一律 locator_unresolved。
  - 不改正文、数值、source_tier、provenance_type、用途、审核状态、source_approved。
  - 不修改评测目录与冻结文件；默认写入新的注册表快照，源注册表只读。
  - 幂等：重复运行不重复写，第二次写入 0 行。

用法：
  python scripts/backfill_corpus_locators.py --category pmid_doi
  python scripts/backfill_corpus_locators.py --category templates
  python scripts/backfill_corpus_locators.py --category food
  python scripts/backfill_corpus_locators.py --category all
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import shutil
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

AI_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = AI_ROOT / "test_results" / "rag_locator_overlay_20261114" / "registry.sqlite3"
DEFAULT_OUT = AI_ROOT / "test_results" / "kb_locator_backfill_20261114"
LIVE_COLLECTIONS = ("kb_guide", "kb_crowd", "kb_literature", "kb_food", "kb_templates")

PMID_SINGLE_RE = re.compile(r"^PMID_(\d+)$", re.I)
PMID_IN_ID_RE = re.compile(r"PMID_(\d+)", re.I)
DOI_IN_ID_RE = re.compile(r"(10\.\d{4,9}/[^\s]+)", re.I)
FOOD_HEADER_FMT = r"^(.*)（{cat}）：每100克可食部含"

ALLOWED_ADDED_KEYS = {
    "pmid", "doi", "source_id", "locator", "source_url", "locator_kind",
    "locator_derivation", "source_table", "source_table_row", "source_class",
    "non_public_literature_source", "card_id",
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def utc_now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def connect(path: Path, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    else:
        conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def load_live_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    marks = ",".join("?" * len(LIVE_COLLECTIONS))
    sql = f"""
        select a.collection_name, a.document_id, a.chunk_id, a.source_id, a.role,
               a.metadata_json, a.original_document, a.review_status,
               s.locator as source_locator, s.label as source_label,
               s.review_status as source_review_status
          from alias a
          join source s on s.source_id = a.source_id
         where a.collection_name in ({marks})
         order by a.collection_name, a.document_id, a.chunk_id
    """
    return conn.execute(sql, LIVE_COLLECTIONS).fetchall()


def protected_digest(conn: sqlite3.Connection) -> str:
    marks = ",".join("?" * len(LIVE_COLLECTIONS))
    sql = f"""
        select a.collection_name, a.document_id, a.chunk_id, a.source_id, a.role,
               a.original_document, a.review_status,
               c.text, c.normalized_hash,
               s.label, s.review_status
          from alias a
          left join chunk c on c.chunk_id = a.chunk_id
          left join source s on s.source_id = a.source_id
         where a.collection_name in ({marks})
         order by a.collection_name, a.document_id, a.chunk_id
    """
    h = hashlib.sha256()
    for row in conn.execute(sql, LIVE_COLLECTIONS):
        h.update(json.dumps(list(row), ensure_ascii=False, sort_keys=False).encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def version_text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        return value or None
    if isinstance(value, bool):
        return None
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, int):
        return str(value)
    return None


def parse_doi(raw: str) -> str:
    return raw.strip().rstrip(".,;:)]}）】、")


def classify_pmid_doi(document_id: str) -> dict:
    """返回 {candidate, status, kind, identifier, reason}。"""
    did = document_id.strip()
    if PMID_SINGLE_RE.fullmatch(did):
        pmid = PMID_SINGLE_RE.fullmatch(did).group(1)
        if not (1 <= len(pmid) <= 9) or int(pmid) <= 0:
            return {"candidate": True, "status": "unresolved", "kind": "pmid",
                    "identifier": None, "reason": "invalid_pmid_value"}
        return {"candidate": True, "status": "resolved", "kind": "pmid",
                "identifier": pmid, "reason": None}

    if did.upper().startswith("MERGED") and PMID_IN_ID_RE.search(did):
        pmids = sorted(set(PMID_IN_ID_RE.findall(did)))
        if len(pmids) == 1:
            pmid = pmids[0]
            if not (1 <= len(pmid) <= 9) or int(pmid) <= 0:
                return {"candidate": True, "status": "unresolved", "kind": "pmid",
                        "identifier": None, "reason": "invalid_pmid_value"}
            return {"candidate": True, "status": "resolved", "kind": "pmid",
                    "identifier": pmid, "reason": None}
        return {"candidate": True, "status": "unresolved", "kind": "pmid",
                "identifier": None, "reason": "multiple_distinct_pmid_in_id"}

    dois = sorted({parse_doi(x) for x in DOI_IN_ID_RE.findall(did)})
    if dois:
        dois = [x for x in dois if re.fullmatch(r"10\.\d{4,9}/\S+", x)]
        if len(dois) == 1:
            return {"candidate": True, "status": "resolved", "kind": "doi",
                    "identifier": dois[0], "reason": None}
        if len(dois) > 1:
            return {"candidate": True, "status": "unresolved", "kind": "doi",
                    "identifier": None, "reason": "multiple_distinct_doi_in_id"}
    return {"candidate": False, "status": "not_candidate", "kind": None,
            "identifier": None, "reason": None}


def build_pmid_doi_plan(row: sqlite3.Row) -> dict | None:
    c = classify_pmid_doi(row["document_id"])
    if not c["candidate"]:
        return None
    plan = {"row": row, "kind": c["kind"], "status": c["status"], "reason": c["reason"],
            "identifier": c["identifier"], "additions": {}, "locator": None,
            "basis": None}
    if c["status"] == "unresolved":
        return plan
    rid = c["identifier"]
    if c["kind"] == "pmid":
        plan["locator"] = f"pmid:{rid}"
        plan["additions"] = {
            "pmid": rid,
            "source_id": f"pubmed:{rid}",
            "locator": plan["locator"],
            "source_url": f"https://pubmed.ncbi.nlm.nih.gov/{rid}/",
            "locator_kind": "bibliographic_pmid",
            "locator_derivation": "document_id",
        }
        plan["basis"] = f"document_id 形如 PMID_<数字>，唯一 PMID={rid}"
    else:
        plan["locator"] = f"doi:{rid}"
        plan["additions"] = {
            "doi": rid,
            "source_id": f"doi:{rid}",
            "locator": plan["locator"],
            "source_url": f"https://doi.org/{rid}",
            "locator_kind": "bibliographic_doi",
            "locator_derivation": "document_id",
        }
        plan["basis"] = f"document_id 内唯一 DOI={rid}"
    return plan


def build_template_plan(row: sqlite3.Row) -> dict:
    meta = json.loads(row["metadata_json"] or "{}")
    plan = {"row": row, "kind": "template", "status": "resolved", "reason": None,
            "identifier": None, "additions": {}, "locator": None, "basis": None}
    card_id = meta.get("card_id")
    # 已回填过的记录以既有的 locator_derivation 为准，避免首次为 6 条缺 card_id
    # 的记录补写 card_id 后，复跑被误判成 metadata.card_id 而产生假冲突。
    existing_derivation = meta.get("locator_derivation")
    if isinstance(existing_derivation, str) and existing_derivation.endswith("+metadata.version"):
        cid_source = existing_derivation[: -len("+metadata.version")]
        if cid_source not in ("metadata.card_id", "document_id"):
            cid_source = "metadata.card_id"
    elif isinstance(card_id, str) and card_id.strip():
        cid_source = "metadata.card_id"
    else:
        cid_source = "document_id"
    if cid_source == "metadata.card_id" and (not isinstance(card_id, str) or not card_id.strip()):
        cid_source = "document_id"
    if cid_source == "document_id":
        card_id = row["document_id"].strip()
    card_id = card_id.strip()
    version = version_text(meta.get("version"))
    if not card_id:
        plan["status"] = "unresolved"
        plan["reason"] = "missing_card_id"
        return plan
    if not version:
        plan["status"] = "unresolved"
        plan["reason"] = "missing_version"
        return plan
    loc = f"template:{card_id}@{version}"
    plan["identifier"] = loc
    plan["locator"] = loc
    plan["additions"] = {
        "source_id": loc,
        "locator": loc,
        "locator_kind": "generated_template",
        "locator_derivation": f"{cid_source}+metadata.version",
        "source_class": "synthetic_template",
        "non_public_literature_source": True,
    }
    if cid_source == "document_id":
        plan["additions"]["card_id"] = card_id
    plan["basis"] = f"card_id 来源={cid_source}；version={version}"
    return plan


def parse_food_name(row: sqlite3.Row, meta: dict) -> tuple[str | None, str | None]:
    category = meta.get("category")
    if not isinstance(category, str) or not category.strip():
        return None, "missing_food_category"
    pattern = FOOD_HEADER_FMT.format(cat=re.escape(category))
    match = re.match(pattern, row["original_document"] or "")
    if not match:
        return None, "food_name_parse_failed"
    name = match.group(1).strip()
    if not name:
        return None, "food_name_empty"
    return name, None


def build_food_plans(rows: list[sqlite3.Row]) -> list[dict]:
    plans: list[dict] = []
    parsed: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        if row["collection_name"] != "kb_food":
            continue
        meta = json.loads(row["metadata_json"] or "{}")
        plan = {"row": row, "kind": "food", "status": "resolved", "reason": None,
                "identifier": None, "additions": {}, "locator": None, "basis": None}
        name, reason = parse_food_name(row, meta)
        plan["food_name"] = name
        table = meta.get("source")
        if not row["document_id"].startswith("kb_food_cfcd_"):
            plan["status"] = "unresolved"
            plan["reason"] = "not_single_food_table_row"
        elif reason:
            plan["status"] = "unresolved"
            plan["reason"] = reason
        elif not isinstance(table, str) or not table.strip():
            plan["status"] = "unresolved"
            plan["reason"] = "missing_source_table"
        else:
            parsed[name].append(plan)
            plan["source_table"] = table.strip()
        plans.append(plan)

    dup_names = {name for name, group in parsed.items() if len(group) > 1}
    for name, group in parsed.items():
        if name not in dup_names:
            continue
        for plan in group:
            plan["status"] = "unresolved"
            plan["reason"] = "ambiguous_duplicate_food_name"

    for plan in plans:
        if plan["status"] != "resolved":
            continue
        table = plan["source_table"]
        name = plan["food_name"]
        loc = f"food-table:{table}#row={name}"
        plan["identifier"] = name
        plan["locator"] = loc
        plan["additions"] = {
            "source_table": table,
            "source_table_row": name,
            "source_id": loc,
            "locator": loc,
            "locator_kind": "food_composition_table_row",
            "locator_derivation": "original_document.header+metadata.source",
        }
        plan["basis"] = f"正文首段食物名={name}，来源表={table}，全库同名行仅 1 条"
    return plans


def existing_conflict(meta: dict, additions: dict) -> str | None:
    for key, value in additions.items():
        if key in meta and meta[key] != value:
            return f"existing_field_conflict:{key}"
    return None


def deterministic_samples(plans: list[dict], n: int = 5) -> list[dict]:
    resolved = sorted([p for p in plans if p["status"] == "resolved"],
                      key=lambda p: (p["row"]["collection_name"], p["row"]["document_id"]))
    if not resolved:
        return []
    rng = random.Random(20261114)
    picked = resolved if len(resolved) <= n else rng.sample(resolved, n)
    out = []
    for p in picked:
        row = p["row"]
        out.append({
            "collection": row["collection_name"],
            "document_id": row["document_id"],
            "chunk_id": row["chunk_id"],
            "source_id_column": row["source_id"],
            "record_content": (row["original_document"] or "")[:300],
            "basis": p["basis"],
            "result": {"locator": p["locator"], "fields": p["additions"]},
        })
    return out


def unresolved_examples(plans: list[dict], n: int = 8) -> list[dict]:
    unresolved = sorted([p for p in plans if p["status"] == "unresolved"],
                        key=lambda p: (p["row"]["collection_name"], p["row"]["document_id"]))
    return [{
        "collection": p["row"]["collection_name"],
        "document_id": p["row"]["document_id"],
        "reason": p["reason"],
        "record_content": (p["row"]["original_document"] or "")[:160],
    } for p in unresolved[:n]]


def apply_plans(conn: sqlite3.Connection, plans: list[dict], orig_meta: dict) -> dict:
    stats = {"metadata_rows": 0, "locator_rows": 0, "already_applied": 0,
             "conflicts": 0, "conflict_reasons": Counter(), "unresolved": 0}
    for plan in plans:
        if plan["status"] != "resolved":
            stats["unresolved"] += 1
            continue
        row = plan["row"]
        key = (row["collection_name"], row["document_id"], row["chunk_id"])
        meta = dict(orig_meta[key])
        conflict = existing_conflict(meta, plan["additions"])
        if conflict:
            stats["conflicts"] += 1
            stats["conflict_reasons"][conflict] += 1
            plan["status"] = "unresolved"
            plan["reason"] = conflict
            continue
        current_locator = row["source_locator"] or ""
        if current_locator and current_locator != plan["locator"]:
            stats["conflicts"] += 1
            stats["conflict_reasons"]["locator_already_set_by_other"] += 1
            plan["status"] = "unresolved"
            plan["reason"] = "locator_already_set_by_other"
            continue
        meta_dirty = any(meta.get(k) != v for k, v in plan["additions"].items())
        locator_dirty = current_locator != plan["locator"]
        if not meta_dirty and not locator_dirty:
            stats["already_applied"] += 1
            continue
        if meta_dirty:
            merged = dict(meta)
            merged.update(plan["additions"])
            conn.execute(
                "update alias set metadata_json=? where collection_name=? and document_id=? and chunk_id=?",
                (json.dumps(merged, ensure_ascii=False), row["collection_name"],
                 row["document_id"], row["chunk_id"]),
            )
            stats["metadata_rows"] += 1
        if locator_dirty:
            conn.execute("update source set locator=? where source_id=?",
                         (plan["locator"], row["source_id"]))
            stats["locator_rows"] += 1
    return stats


def coverage_snapshot(conn: sqlite3.Connection) -> dict:
    marks = ",".join("?" * len(LIVE_COLLECTIONS))
    total = conn.execute(
        f"select count(*) from alias where collection_name in ({marks})", LIVE_COLLECTIONS
    ).fetchone()[0]
    rows = conn.execute(
        f"""select a.metadata_json, s.locator
              from alias a join source s on s.source_id=a.source_id
             where a.collection_name in ({marks})""",
        LIVE_COLLECTIONS,
    ).fetchall()
    locator_nonempty = 0
    first_hand = 0
    by_kind: Counter = Counter()
    for meta_json, locator in rows:
        meta = json.loads(meta_json or "{}")
        if locator:
            locator_nonempty += 1
            if locator.startswith("local-pdf:") or meta.get("locator_status") == "verified_local_pdf":
                first_hand += 1
                by_kind["preexisting_local_pdf_anchor"] += 1
            else:
                by_kind[meta.get("locator_kind") or "unknown"] += 1
    return {
        "total_live_records": total,
        "machine_resolvable_locator": locator_nonempty,
        "first_hand_primary_anchor": first_hand,
        "by_locator_kind": dict(sorted(by_kind.items())),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--category", choices=("pmid_doi", "templates", "food", "all"),
                        default="all")
    parser.add_argument("--source-registry", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    source = args.source_registry.resolve()
    out_dir = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "registry.sqlite3"
    backup = out_dir / "registry_before.sqlite3"

    if not source.exists():
        print(f"source registry not found: {source}", file=sys.stderr)
        return 2
    if not target.exists():
        shutil.copy2(source, target)
        print(f"[init] copied source -> {target}")
    if not backup.exists():
        shutil.copy2(target, backup)
        print(f"[init] backup -> {backup}")

    source_sha = sha256_file(source)
    backup_sha = sha256_file(backup)
    before_sha = sha256_file(target)

    conn = connect(target)
    try:
        integrity_before = conn.execute("pragma integrity_check").fetchone()[0]
        digest_before = protected_digest(conn)
        rows = load_live_rows(conn)
        orig_meta = {
            (r["collection_name"], r["document_id"], r["chunk_id"]):
                json.loads(r["metadata_json"] or "{}")
            for r in rows
        }
        coverage_before = coverage_snapshot(conn)

        enabled = {"pmid_doi", "templates", "food"} if args.category == "all" else {args.category}

        pmid_plans: list[dict] = []
        if "pmid_doi" in enabled:
            for r in rows:
                plan = build_pmid_doi_plan(r)
                if plan:
                    pmid_plans.append(plan)
        template_plans = [build_template_plan(r) for r in rows
                          if "templates" in enabled and r["collection_name"] == "kb_templates"]
        food_plans = build_food_plans(rows) if "food" in enabled else []

        all_plans = pmid_plans + template_plans + food_plans
        stats = apply_plans(conn, all_plans, orig_meta)
        conn.commit()

        digest_after = protected_digest(conn)
        integrity_after = conn.execute("pragma integrity_check").fetchone()[0]
        coverage_after = coverage_snapshot(conn)

        # 校验既有元数据键值未被改动
        rows_after = load_live_rows(conn)
        meta_after = {
            (r["collection_name"], r["document_id"], r["chunk_id"]):
                json.loads(r["metadata_json"] or "{}")
            for r in rows_after
        }
        changed_existing = []
        for key, meta in orig_meta.items():
            new_meta = meta_after.get(key, {})
            for k, v in meta.items():
                if new_meta.get(k) != v:
                    changed_existing.append(f"{key}:{k}")
            extra = set(new_meta) - set(meta) - ALLOWED_ADDED_KEYS
            if extra:
                changed_existing.append(f"{key}:unexpected_keys={sorted(extra)}")
    finally:
        conn.close()

    after_sha = sha256_file(target)

    def category_report(plans: list[dict]) -> dict:
        cand = [p for p in plans]
        resolved = [p for p in plans if p["status"] == "resolved"]
        unresolved = [p for p in plans if p["status"] == "unresolved"]
        by_reason = Counter(p["reason"] for p in unresolved)
        by_collection = defaultdict(lambda: {"candidate": 0, "resolved": 0, "unresolved": 0})
        for p in cand:
            coll = p["row"]["collection_name"]
            by_collection[coll]["candidate"] += 1
            by_collection[coll][p["status"]] += 1
        by_kind = Counter(p["kind"] for p in resolved)
        return {
            "candidate": len(cand),
            "resolved": len(resolved),
            "locator_unresolved": len(unresolved),
            "failure_reasons": dict(sorted(by_reason.items())),
            "by_collection": dict(sorted(by_collection.items())),
            "resolved_by_kind": dict(sorted(by_kind.items())),
            "samples": deterministic_samples(cand, 5),
            "unresolved_examples": unresolved_examples(cand, 10),
        }

    report = {
        "schema": "kb_locator_backfill/v1",
        "generated_at": utc_now(),
        "category_run": args.category,
        "source_registry": str(source),
        "source_registry_sha256": source_sha,
        "target_registry": str(target),
        "backup_registry": str(backup),
        "backup_sha256": backup_sha,
        "target_sha256_before_run": before_sha,
        "target_sha256_after_run": after_sha,
        "protected_digest_before": digest_before,
        "protected_digest_after": digest_after,
        "protected_digest_unchanged": digest_before == digest_after,
        "integrity_check": {"before": integrity_before, "after": integrity_after},
        "existing_metadata_changed": changed_existing,
        "coverage_before": coverage_before,
        "coverage_after": coverage_after,
        "writes": {
            "metadata_rows": stats["metadata_rows"],
            "locator_rows": stats["locator_rows"],
            "already_applied": stats["already_applied"],
            "conflicts": stats["conflicts"],
            "conflict_reasons": dict(stats["conflict_reasons"]),
            "unresolved": stats["unresolved"],
        },
        "categories": {},
    }
    if "pmid_doi" in enabled:
        report["categories"]["pmid_doi"] = category_report(pmid_plans)
    if "templates" in enabled:
        report["categories"]["templates"] = category_report(template_plans)
    if "food" in enabled:
        report["categories"]["food"] = category_report(food_plans)

    report_path = out_dir / f"backfill_report_{args.category}.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({
        "category": args.category,
        "target": str(target),
        "before_sha256": before_sha,
        "after_sha256": after_sha,
        "protected_digest_unchanged": digest_before == digest_after,
        "integrity_after": integrity_after,
        "existing_metadata_changed": len(changed_existing),
        "writes": report["writes"],
        "categories": {
            k: {kk: v[kk] for kk in ("candidate", "resolved", "locator_unresolved", "failure_reasons")}
            for k, v in report["categories"].items()
        },
        "coverage_after": coverage_after,
        "report": str(report_path),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
