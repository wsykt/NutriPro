# -*- coding: utf-8 -*-
"""Apply the 2026-11-14 corpus rulings to the shadow registry.

Authority: 协调方（受用户授权代裁，2026-11-14）

This script changes only the five reviewed records. It never approves a source,
never raises a tier, and never edits published article text.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import unicodedata
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in __import__("sys").path:
    __import__("sys").path.insert(0, str(ROOT))

from services.knowledge_policy import resolve_record  # noqa: E402
REGISTRY = ROOT / "test_results/kb_shadow/20261114-182933-549266/registry.sqlite3"
OUT_DIR = ROOT / "test_results/kb_corrections_20261114"
BACKUP = OUT_DIR / "registry_before.sqlite3"
OUT = OUT_DIR / "corrections.json"
AUTHORITY = "协调方（受用户授权代裁，2026-11-14）"
APPLIED_AT = "2026-11-14"

# Local primary/transcription evidence used by the rulings.
LIPID_GUIDE = r"C:\Users\13425\Desktop\知识库迁移包-20261027\pdf\成人高脂血症食养指南（2023年版）.pdf"
LIPID_MANAGEMENT = r"C:\Users\13425\Desktop\知识库迁移包-20261027\pdf\血脂管理指南（2023年）.pdf"
TCNSS = r"C:\Users\13425\Desktop\知识库迁移包-20261027\pdf\TCNSS 012-2021 健康食堂建设管理规范.pdf"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def normalized(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or "")).lower()


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def snapshot(conn: sqlite3.Connection, collection: str, document_id: str) -> Dict[str, Any]:
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "select a.document_id,a.chunk_id,a.source_id,a.original_document,a.metadata_json,"
        "a.review_status,s.label,s.review_status src_status,s.locator "
        "from alias a join source s on s.source_id=a.source_id "
        "where a.collection_name=? and a.document_id=?",
        (collection, document_id),
    ).fetchone()
    if row is None:
        raise SystemExit(f"missing alias: {collection}:{document_id}")
    return {
        "collection": collection,
        "document_id": document_id,
        "chunk_id": row["chunk_id"],
        "source_id": row["source_id"],
        "text": row["original_document"],
        "text_sha256": sha256_text(row["original_document"]),
        "metadata": json.loads(row["metadata_json"]),
        "metadata_sha256": sha256_text(row["metadata_json"]),
        "alias_review_status": row["review_status"],
        "source_review_status": row["src_status"],
        "source_label": row["label"],
        "source_locator": row["locator"],
    }


def policy_snapshot(metadata: Dict[str, Any], collection: str, document_id: str) -> Dict[str, Any]:
    result = resolve_record(metadata, collection=collection, record_id=document_id)
    return {
        "tier": result["tier"],
        "rule": result["rule"],
        "allowed_usages": result["allowed_usages"],
    }


def apply_text_change(
    conn: sqlite3.Connection,
    collection: str,
    document_id: str,
    old: str,
    new: str,
    meta_update: Dict[str, Any],
    label_update: str,
    ruling: str,
    basis: List[Dict[str, Any]],
) -> Dict[str, Any]:
    before = snapshot(conn, collection, document_id)
    text_before = before["text"]
    if text_before.count(old) != 1:
        raise SystemExit(f"{document_id}: expected exactly one {old!r}, found {text_before.count(old)}")
    text_after = text_before.replace(old, new, 1)
    if text_after == text_before:
        raise SystemExit(f"{document_id}: replacement produced no change")

    before_policy = policy_snapshot(before["metadata"], collection, document_id)
    metadata = dict(before["metadata"])
    metadata.update(meta_update)
    after_policy = policy_snapshot(metadata, collection, document_id)
    metadata["corpus_correction"] = {
        "ruling": ruling,
        "authority": AUTHORITY,
        "applied_at": APPLIED_AT,
        "text_before": text_before,
        "text_after": text_after,
        "text_sha256_before": before["text_sha256"],
        "text_sha256_after": sha256_text(text_after),
        "source_label_before": before["source_label"],
        "source_label_after": label_update,
        "policy_tier_before": before_policy["tier"],
        "policy_tier_after": after_policy["tier"],
        "policy_rule_before": before_policy["rule"],
        "policy_rule_after": after_policy["rule"],
        "allowed_usages_before": before_policy["allowed_usages"],
        "allowed_usages_after": after_policy["allowed_usages"],
        "basis": basis,
    }

    old_chunk_id = before["chunk_id"]
    new_hash = sha256_text(normalized(text_after))
    refs = conn.execute("select count(*) from alias where chunk_id=?", (old_chunk_id,)).fetchone()[0]
    conn.execute(
        "insert or replace into chunk(chunk_id,normalized_hash,text) values(?,?,?)",
        (new_hash, new_hash, text_after),
    )
    conn.execute(
        "update alias set chunk_id=?, original_document=?, metadata_json=? "
        "where collection_name=? and document_id=?",
        (new_hash, text_after, json.dumps(metadata, ensure_ascii=False), collection, document_id),
    )
    conn.execute("update source set label=? where source_id=?", (label_update, before["source_id"]))
    if refs == 1:
        conn.execute("delete from chunk where chunk_id=?", (old_chunk_id,))

    after = snapshot(conn, collection, document_id)
    return {
        "ruling": ruling,
        "collection": collection,
        "document_id": document_id,
        "source_id": before["source_id"],
        "chunk_id_before": before["chunk_id"],
        "chunk_id_after": after["chunk_id"],
        "source_label_before": before["source_label"],
        "source_label_after": after["source_label"],
        "policy_tier_before": before_policy["tier"],
        "policy_tier_after": after_policy["tier"],
        "policy_rule_before": before_policy["rule"],
        "policy_rule_after": after_policy["rule"],
        "allowed_usages_before": before_policy["allowed_usages"],
        "allowed_usages_after": after_policy["allowed_usages"],
        "text_before": text_before,
        "text_after": text_after,
        "text_sha256_before": before["text_sha256"],
        "text_sha256_after": after["text_sha256"],
        "alias_review_status": after["alias_review_status"],
        "source_review_status": after["source_review_status"],
        "source_locator": after["source_locator"],
        "basis": basis,
    }


def apply_metadata_only(
    conn: sqlite3.Connection,
    collection: str,
    document_id: str,
    meta_update: Dict[str, Any],
    ruling: str,
    basis: List[Dict[str, Any]],
) -> Dict[str, Any]:
    before = snapshot(conn, collection, document_id)
    before_policy = policy_snapshot(before["metadata"], collection, document_id)
    metadata = dict(before["metadata"])
    metadata.update(meta_update)
    after_policy = policy_snapshot(metadata, collection, document_id)
    metadata["corpus_correction"] = {
        "ruling": ruling,
        "authority": AUTHORITY,
        "applied_at": APPLIED_AT,
        "text_unchanged": True,
        "text_sha256": before["text_sha256"],
        "source_label_before": before["source_label"],
        "source_label_after": before["source_label"],
        "policy_tier_before": before_policy["tier"],
        "policy_tier_after": after_policy["tier"],
        "policy_rule_before": before_policy["rule"],
        "policy_rule_after": after_policy["rule"],
        "allowed_usages_before": before_policy["allowed_usages"],
        "allowed_usages_after": after_policy["allowed_usages"],
        "basis": basis,
    }
    conn.execute(
        "update alias set metadata_json=? where collection_name=? and document_id=?",
        (json.dumps(metadata, ensure_ascii=False), collection, document_id),
    )
    after = snapshot(conn, collection, document_id)
    if after["text"] != before["text"]:
        raise SystemExit(f"{document_id}: text changed in metadata-only correction")
    return {
        "ruling": ruling,
        "collection": collection,
        "document_id": document_id,
        "source_id": before["source_id"],
        "chunk_id_before": before["chunk_id"],
        "chunk_id_after": after["chunk_id"],
        "source_label_before": before["source_label"],
        "source_label_after": after["source_label"],
        "policy_tier_before": before_policy["tier"],
        "policy_tier_after": after_policy["tier"],
        "policy_rule_before": before_policy["rule"],
        "policy_rule_after": after_policy["rule"],
        "allowed_usages_before": before_policy["allowed_usages"],
        "allowed_usages_after": after_policy["allowed_usages"],
        "text_before": before["text"],
        "text_after": after["text"],
        "text_sha256_before": before["text_sha256"],
        "text_sha256_after": after["text_sha256"],
        "alias_review_status": after["alias_review_status"],
        "source_review_status": after["source_review_status"],
        "source_locator": after["source_locator"],
        "basis": basis,
    }


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if not BACKUP.exists():
        shutil.copy2(REGISTRY, BACKUP)
    before_sha = sha256_bytes(BACKUP.read_bytes())

    with closing(sqlite3.connect(REGISTRY)) as conn, conn:
        results = []

        results.append(apply_text_change(
            conn,
            "kb_crowd",
            "kb_crowd_hyperlipidemia",
            "每日烹调油25-30g",
            "每日烹调油不超过25g",
            {
                "source": "成人高脂血症食养指南（2023年版）; 血脂管理指南（2023年）",
                "population_scope": "高血脂",
                "general_adult_value_excluded": True,
                "correction_scope_note": "仅烹调油数值与高血脂人群限定经两份本地原件核对；同条其他数值未在本次裁定范围内。",
            },
            "成人高脂血症食养指南（2023年版）; 血脂管理指南（2023年）",
            "R1",
            [
                {"file": LIPID_GUIDE, "page": 7, "quote": "每日烹调油应不超过25g", "level": "一手官方指南"},
                {"file": LIPID_MANAGEMENT, "page": 12, "table": "表10", "quote": "每日20~25g", "level": "一手官方指南"},
            ],
        ))

        results.append(apply_text_change(
            conn,
            "kb_guide",
            "kb_guide_2022_rec4",
            "蔬菜每天500g以上",
            "蔬菜每天300-500g",
            {
                "source": "TCNSS 012-2021 表3（转述：原标注《中国居民膳食指南2022》，原件未入库）",
                "provenance_type": "secondary_transcription",
                "claimed_source": "中国居民膳食指南2022",
                "claimed_source_original_present": False,
                "verified_source": "TCNSS 012-2021 健康食堂建设管理规范 表3",
                "verified_source_tier": "C_secondary",
                "public_citation_eligible": False,
                "correction_scope_note": "仅蔬菜数值经 TCNSS 012-2021 表3 核对；同条其他数值仍为原转述，未逐项核对。",
            },
            "TCNSS 012-2021 表3（转述：原标注《中国居民膳食指南2022》，原件未入库）",
            "R2",
            [
                {"file": TCNSS, "page": 8, "table": "表3", "quote": "蔬菜类/g 300~500", "level": "一手团体标准（表注参考《中国居民膳食指南》）"},
            ],
        ))

        results.append(apply_metadata_only(
            conn,
            "kb_crowd",
            "kb_crowd_fitness_phases",
            {
                "verification_status": "unverifiable",
                "corpus_value_unchanged": True,
                "procurement_required": [
                    "《国际运动营养学会（ISSN）立场声明：蛋白质与运动》（ISSN Position Stand: Protein and Exercise, Jäger et al., 2017）",
                ],
            },
            "R3",
            [
                {"finding": "本地 PDF 无“增肌”或“热量盈余”原文", "level": "无本地原件"},
                {"finding": "成人高脂血症食养指南 p6 的 300-500kcal 为减重缺口，方向相反，不能作反证", "file": LIPID_GUIDE, "page": 6},
            ],
        ))

        results.append(apply_metadata_only(
            conn,
            "kb_crowd",
            "kb_crowd_weight_loss",
            {
                "verification_status": "unverifiable",
                "corpus_value_unchanged": True,
                "procurement_required": [
                    "《中国超重/肥胖医学营养治疗指南（2021）》",
                ],
            },
            "R3",
            [
                {"finding": "本地 2024 肥胖食养指南 p12 为每周0.5~1kg，与语料0.25-0.5kg不一致", "file": r"C:\Users\13425\Desktop\知识库迁移包-20261027\pdf\食养指南 成人肥胖（2024年版）.pdf", "page": 12},
                {"finding": "语料引用的 2021 指南本地无原件，无法判定 2021 原文口径", "level": "无本地原件"},
            ],
        ))

        results.append(apply_metadata_only(
            conn,
            "kb_literature",
            "CDG_INFANT_2022",
            {
                "verification_status": "unverifiable",
                "corpus_value_unchanged": True,
                "procurement_required": [
                    "《中国婴幼儿喂养指南（2022）》（中国营养学会）",
                ],
            },
            "R3",
            [
                {"finding": "本地无婴幼儿喂养指南原件", "level": "无本地原件"},
                {"finding": "本地儿童生长迟缓指南 p7 的 600-800ml 是 2-5 岁饮水，不是 7-12 月龄奶量", "file": r"C:\Users\13425\Desktop\知识库迁移包-20261027\pdf\食养指南 儿童青少年生长迟缓（2023年版）.pdf", "page": 7},
            ],
        ))

        for result in results:
            if result["source_review_status"] != "pending_review":
                raise SystemExit(f"{result['document_id']}: source review status changed")
            if result["alias_review_status"] != "pending_review":
                raise SystemExit(f"{result['document_id']}: alias review status changed")
        if conn.execute("pragma integrity_check").fetchone()[0] != "ok":
            raise SystemExit("registry integrity check failed")

    after_sha = sha256_bytes(REGISTRY.read_bytes())
    payload = {
        "schema": "corpus-rulings-2026-11-14",
        "authority": AUTHORITY,
        "applied_at": APPLIED_AT,
        "registry": str(REGISTRY),
        "registry_before": str(BACKUP),
        "registry_sha256_before": before_sha,
        "registry_sha256_after": after_sha,
        "corrections": results,
        "not_executed": [
            {
                "ruling": "R3",
                "scope": "只登记 unverifiable，不改数值；补采清单见各条目 procurement_required",
            },
            {
                "ruling": "R4",
                "scope": "已发布文章不改",
                "article": "科学减脂：热量缺口与平台期",
                "file": "frontend-health/src/api/articleMock.ts",
                "article_ids": [22, 23, 24],
                "locations": [
                    {"line": 365, "text": "2. **蔬菜够**：每天 500 g，一半深色，先把胃填满"},
                    {"line": 765, "text": "减脂速览：每日缺口300-500 kcal；蛋白质1.6-2.2 g/kg；蔬菜500 g；睡够7小时。"},
                    {"line": 771, "text": "减脂速览：每日缺口300-500 kcal；蛋白质1.6-2.2 g/kg；蔬菜500 g；睡够7小时。"},
                    {"line": 777, "text": "减脂速览：每日缺口300-500 kcal；蛋白质1.6-2.2 g/kg；蔬菜500 g；睡够7小时。"},
                ],
                "status": "pending_professional_review",
            },
        ],
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "registry_sha256_before": before_sha,
        "registry_sha256_after": after_sha,
        "corrections": len(results),
        "out": str(OUT),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
