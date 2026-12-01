"""Build a locator overlay from locally verified PDF page text.

This script NEVER mutates the base registry. It copies the registry to an
overlay path, verifies every locator against a real local PDF (sha256 + page
text fragment + review-batch entry fragment), then writes the locator metadata.

It does NOT approve any source and does NOT change review_status or source_tier.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any, Dict, List

import fitz

ROOT = Path(__file__).resolve().parents[1]
BASE_REGISTRY = ROOT / "test_results/kb_shadow/20261114-182933-549266/registry.sqlite3"
OVERLAY_DIR = ROOT / "test_results/rag_locator_overlay_20261114"
OVERLAY_REGISTRY = OVERLAY_DIR / "registry.sqlite3"
BATCH_DIR = ROOT / "knowledge/review_batches"
ACTION_PDF = Path(r"C:\Users\13425\Desktop\知识库迁移包-20261027\pdf\行业报告 科学营养餐桌·全民高质量膳食促进行动报告.pdf")
ACTION_BATCH = BATCH_DIR / "cn-rebuilt-cn-nnw-diet-action-report.json"
LIVE = {"kb_guide", "kb_crowd", "kb_literature", "kb_food", "kb_templates"}

# Every locator below was manually matched to a real PDF page. Offsets are
# against the whitespace-free normalized page text (NFKC + dash unification);
# entry offsets are against the review-batch entry text.
LOCATORS: List[Dict[str, Any]] = [
    {
        "case_ids": ["ho_macro_ratio"],
        "collection": "kb_guide",
        "document_id": "health_16",
        "batch_entry_id": "cn-nnw-diet-action-report-p18-o0-ca282348853e2efd",
        "pdf_page": 18,
        "printed_page": 15,
        "entry_char": [86, 130],
        "page_char": [86, 130],
        "quote": "碳水化合物供能占膳食总能量的50%~65%,蛋白质占10%~15%,脂肪占20%~30%",
        "anchor": "准则一·平衡膳食模式段",
        "note": "行业报告转述《中国居民膳食指南2022》平衡膳食模式段；不是指南原件。",
    },
    {
        "case_ids": ["ho_fish_weekly"],
        "collection": "kb_guide",
        "document_id": "kb_guide_2022_rec3",
        "batch_entry_id": "cn-nnw-diet-action-report-p18-o548-993239239be765c6",
        "pdf_page": 18,
        "printed_page": 15,
        "entry_char": [208, 228],
        "page_char": [756, 776],
        "quote": "相当于每周摄入鱼类2次或300~500g",
        "anchor": "准则四·适量吃鱼、禽、蛋、瘦肉段",
        "note": "行业报告转述膳食指南；原文为“相当于每周摄入鱼类2次或300~500g”。",
    },
    {
        "case_ids": ["ho_water_adult_male"],
        "collection": "kb_guide",
        "document_id": "kb_guide_2022_rec5",
        "batch_entry_id": "cn-nnw-diet-action-report-p19-o0-2ec6fa02ef488053",
        "pdf_page": 19,
        "printed_page": 16,
        "entry_char": [288, 338],
        "page_char": [288, 338],
        "quote": "建议低身体活动水平的成年人每天饮7~8杯水,相当于男性每天喝水1700ml,女性每天喝水1500ml",
        "anchor": "准则六·规律进餐，足量饮水段",
        "note": "行业报告转述膳食指南；原文含“低身体活动水平的成年人”人群限定。",
    },
    {
        "case_ids": ["ho_cdg_china_salt_oil"],
        "collection": "kb_literature",
        "document_id": "CDG_CHINA_2022",
        "batch_entry_id": "cn-nnw-diet-action-report-p19-o0-2ec6fa02ef488053",
        "pdf_page": 19,
        "printed_page": 16,
        "entry_char": [2, 24],
        "page_char": [2, 24],
        "quote": "人每天摄入食盐不超过5g、烹调油25~30g",
        "anchor": "准则五·少盐少油，控糖限酒段（跨页承接第18页末“推荐成年”）",
        "note": "该句跨页：第18页末尾为“推荐成年”，第19页开头为“人每天摄入食盐不超过5g、烹调油25~30g”。",
        "related_pages": [18],
    },
]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def norm(text: str) -> str:
    value = unicodedata.normalize("NFKC", text)
    for dash in ["～", "~", "—", "–", "−", "－"]:
        value = value.replace(dash, "-")
    return re.sub(r"\s+", "", value)


def content_digest(conn: sqlite3.Connection) -> str:
    rows = conn.execute(
        """
        select a.collection_name, a.document_id, a.chunk_id, a.source_id, a.role,
               a.original_document, a.review_status, c.normalized_hash, c.text
        from alias a join chunk c on c.chunk_id = a.chunk_id
        where a.collection_name in ('kb_guide','kb_crowd','kb_literature','kb_food','kb_templates')
        order by a.collection_name, a.document_id
        """
    ).fetchall()
    return sha256_text(canonical([list(row) for row in rows]))


def main() -> int:
    OVERLAY_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(BASE_REGISTRY, OVERLAY_REGISTRY)

    batch = json.loads(ACTION_BATCH.read_text(encoding="utf-8"))
    entries = {entry["id"]: entry for entry in batch["entries"]}
    pdf_sha = sha256_bytes(ACTION_PDF.read_bytes())
    doc = fitz.open(ACTION_PDF)

    base_conn = sqlite3.connect(f"file:{BASE_REGISTRY}?mode=ro", uri=True)
    base_conn.row_factory = sqlite3.Row
    before_content = content_digest(base_conn)
    base_conn.close()

    overlay = sqlite3.connect(OVERLAY_REGISTRY)
    overlay.row_factory = sqlite3.Row
    report_entries = []

    for spec in LOCATORS:
        entry = entries.get(spec["batch_entry_id"])
        if entry is None:
            raise SystemExit(f"missing review-batch entry: {spec['batch_entry_id']}")
        if entry.get("source_file_sha256") != pdf_sha:
            raise SystemExit(f"pdf sha mismatch for {spec['batch_entry_id']}")

        start, end = spec["entry_char"]
        if entry["text"][start:end] != spec["quote"]:
            raise SystemExit(f"entry fragment mismatch at {spec['batch_entry_id']}: "
                             f"{entry['text'][start:end]!r} != {spec['quote']!r}")

        page_norm = norm(doc[spec["pdf_page"] - 1].get_text())
        page_quote = norm(spec["quote"])
        pos = page_norm.find(page_quote)
        if pos < 0:
            raise SystemExit(f"pdf fragment not found: {spec['batch_entry_id']} page {spec['pdf_page']}")
        if [pos, pos + len(page_quote)] != spec["page_char"]:
            raise SystemExit(f"pdf offset mismatch: {pos}-{pos+len(page_quote)} != {spec['page_char']}")

        row = overlay.execute(
            "select a.* from alias a where a.collection_name=? and a.document_id=?",
            (spec["collection"], spec["document_id"]),
        ).fetchone()
        if row is None:
            raise SystemExit(f"missing alias: {spec['collection']}:{spec['document_id']}")
        source = overlay.execute("select * from source where source_id=?", (row["source_id"],)).fetchone()
        if source is None:
            raise SystemExit(f"missing source: {row['source_id']}")
        if source["review_status"] != "pending_review":
            raise SystemExit(f"refusing to touch non-pending source: {source['source_id']}")

        rel_pdf = str(ACTION_PDF.relative_to(Path(r"C:\Users\13425\Desktop")))
        locator = (f"local-pdf:{rel_pdf}#page={spec['pdf_page']}"
                   f"&chars={spec['page_char'][0]}-{spec['page_char'][1]}&sha256={pdf_sha}")
        metadata = json.loads(row["metadata_json"])
        original_metadata = dict(metadata)
        metadata.update({
            "source_id": row["source_id"],
            "locator": locator,
            "path": str(ACTION_PDF),
            "anchor": spec["anchor"],
            "source_file_sha256": pdf_sha,
            "source_page": spec["pdf_page"],
            "locator_status": "verified_local_pdf",
            "locator_kind": "secondary_transcription",
            "locator_document": str(ACTION_PDF),
            "locator_document_label": "行业报告 科学营养餐桌·全民高质量膳食促进行动报告",
            "locator_document_tier": "C_secondary",
            "locator_pdf_sha256": pdf_sha,
            "locator_pdf_page": spec["pdf_page"],
            "locator_printed_page": spec["printed_page"],
            "locator_page_char_start": spec["page_char"][0],
            "locator_page_char_end": spec["page_char"][1],
            "locator_entry_id": spec["batch_entry_id"],
            "locator_entry_char_start": spec["entry_char"][0],
            "locator_entry_char_end": spec["entry_char"][1],
            "locator_quote": spec["quote"],
            "locator_anchor": spec["anchor"],
            "locator_verified_at": "2026-11-14",
            "locator_note": spec["note"],
            "transcribed_primary": "中国居民膳食指南2022",
            "public_citation_eligible": False,
            "approval_state": "materials_ready_pending_human_review",
            "usage_review": {
                "public_citation": "blocked_tier_C_secondary",
                "numeric_basis": "blocked_tier_not_A_official",
                "individual_advice": "blocked_tier_not_A_official",
                "assist_explanation": "pending_human_approval",
                "internal_reference": "pending_human_approval",
            },
        })
        for key, value in original_metadata.items():
            if metadata.get(key) != value:
                raise SystemExit(f"metadata overwrite detected for {key}")

        overlay.execute("update source set locator=? where source_id=?", (locator, row["source_id"]))
        overlay.execute("update alias set metadata_json=? where collection_name=? and document_id=?",
                        (json.dumps(metadata, ensure_ascii=False), spec["collection"], spec["document_id"]))
        if overlay.execute("select review_status from source where source_id=?", (row["source_id"],)).fetchone()[0] != "pending_review":
            raise SystemExit("review_status changed unexpectedly")

        report_entries.append({
            "case_ids": spec["case_ids"],
            "collection": spec["collection"],
            "document_id": spec["document_id"],
            "source_id": row["source_id"],
            "source_label": source["label"],
            "source_review_status": source["review_status"],
            "source_approved": False,
            "locator": locator,
            "path": str(ACTION_PDF),
            "anchor": spec["anchor"],
            "source_file_sha256": pdf_sha,
            "locator_kind": "secondary_transcription",
            "original_document_pdf": str(ACTION_PDF),
            "pdf_sha256": pdf_sha,
            "pdf_page": spec["pdf_page"],
            "printed_page": spec["printed_page"],
            "quote": spec["quote"],
            "review_batch_path": str(ACTION_BATCH),
            "review_batch_entry_id": spec["batch_entry_id"],
            "derived_from": entry.get("derived_from"),
            "source_page_text_sha256": entry.get("source_page_text_sha256"),
            "page_char": spec["page_char"],
            "entry_char": spec["entry_char"],
            "verification": {
                "pdf_sha256_matches_review_batch": True,
                "fragment_found_in_pdf_page": True,
                "fragment_found_in_review_batch_entry": True,
                "offsets_match_both": True,
            },
            "tier_recommended": "C_secondary",
            "tier_policy_rule": "industry_action_report",
            "public_citation_eligible": False,
            "approval_state": "materials_ready_pending_human_review",
            "note": spec["note"],
        })

    after_content = content_digest(overlay)
    if before_content != after_content:
        raise SystemExit("content digest changed; refusing to keep overlay")

    overlay.commit()
    overlay.close()

    manifest = {
        "schema": "rag-locator-overlay-v1",
        "generated_at": "2026-11-14",
        "base_registry": str(BASE_REGISTRY),
        "overlay_registry": str(OVERLAY_REGISTRY),
        "base_registry_sha256": sha256_bytes(BASE_REGISTRY.read_bytes()),
        "overlay_registry_sha256": sha256_bytes(OVERLAY_REGISTRY.read_bytes()),
        "corpus_content_sha256_before": before_content,
        "corpus_content_sha256_after": after_content,
        "content_unchanged": before_content == after_content,
        "live_records": 4707,
        "locator_records_added": len(report_entries),
        "source_approved_changed": 0,
        "review_status_changed": 0,
        "tier_changed": 0,
        "entries": report_entries,
        "pending_approval": [
            {
                "source_id": item["source_id"],
                "source_label": item["source_label"],
                "document_id": f"{item['collection']}:{item['document_id']}",
                "locator_document": item["original_document_pdf"],
                "tier_recommended": "C_secondary",
                "usages_requested": ["assist_explanation", "internal_reference"],
                "usages_blocked": ["public_citation", "numeric_basis", "individual_advice"],
                "approval_action_required": "human_review",
                "note": "材料齐备；行业报告转述膳食指南，C 级，不得自行升为 A/B，不得自行置 approved。",
            }
            for item in report_entries
        ],
    }
    (OVERLAY_DIR / "locator_evidence.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "overlay_registry": str(OVERLAY_REGISTRY),
        "base_sha": manifest["base_registry_sha256"][:16],
        "overlay_sha": manifest["overlay_registry_sha256"][:16],
        "content_unchanged": manifest["content_unchanged"],
        "locator_records_added": manifest["locator_records_added"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
