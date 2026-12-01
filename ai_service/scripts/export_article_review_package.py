# -*- coding: utf-8 -*-
"""从已保存的生成产物导出一份「专业审核包」（不调用任何模型，不做审核结论）。

为什么需要这个脚本
------------------
审核人拿到的不能只是"一篇正文 + 一句请审一下"。他需要知道：

- 我审的是哪一版？正文、证据、图表材料各自的哈希是多少？
- 这是模型原稿还是做过确定性修订？改了哪些地方？
- 哪些句子被机器绑定过来源，哪些只是待人工判断？
- 速读 / 深度 / 综述三档分别能看到哪些证据？
- 我签字后，系统靠什么字段把"我 / 何时 / 针对哪版 / 范围"固定下来？

本脚本只做**材料整理与哈希固定**。它不会写 approved、不会生成审核人、
不会把 `clinical_review_complete` 改成 true。审核结论只能由人在管理端逐条提交。

用法：
    python scripts/export_article_review_package.py \
        test_results/wp03-rerun-20261113/artifacts/task-02/result.json \
        --out test_results/r05-20261114 --label task-02
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

AI_SERVICE_DIR = Path(__file__).resolve().parent.parent
if str(AI_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE_DIR))

from services.article_claim_binding import bind_article_claims  # noqa: E402
from scripts.replay_validation import (  # noqa: E402
    _evidence_records,
    normalize_article_for_replay,
)


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sha256_json(value: Any) -> str:
    return _sha256_text(json.dumps(value, ensure_ascii=False, sort_keys=True))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _views(value: Any) -> List[str]:
    return [str(item) for item in (value or [])]


def build_package(result_path: Path, label: str, length_type: str = "") -> Dict[str, Any]:
    result = json.loads(result_path.read_text(encoding="utf-8"))
    original_article = str(result.get("article") or "")
    ledger = result.get("claim_ledger") or {}
    records = _evidence_records(result)

    normalized = normalize_article_for_replay(original_article, ledger)
    article = normalized["article"]
    binding = bind_article_claims(article, records, ledger)

    chart_report = {
        "artifact_chart_normalization_report": result.get("chart_normalization_report") or {},
        "replay_core_chart_report": normalized["core_chart_report"],
        "replay_chart_shape_report": normalized["chart_shape_report"],
        "replay_heading_renumber_report": normalized["heading_renumber_report"],
    }

    review_items = []
    for item in binding["review_packet"]["items"]:
        review_items.append({
            **item,
            "views": _views(item.get("views")),
            # 以下是人工审核时才允许填写的字段。导出阶段一律留空，
            # 不预填姓名、不预填时间、不预填结论。
            "reviewer": None,
            "reviewed_at": None,
            "review_scope": None,
            "reviewed_version_sha256": None,
        })

    by_view: Dict[str, List[Dict[str, Any]]] = {"short": [], "medium": [], "long": []}
    for item in binding["public_evidence"]:
        views = _views(item.get("views")) or ["short", "medium", "long"]
        for view in views:
            if view in by_view:
                by_view[view].append({
                    "paragraph_id": item.get("paragraph_id"),
                    "section": item.get("section"),
                    "text": item.get("text"),
                    "reference": (item.get("source") or {}).get("reference"),
                    "tier": (item.get("source") or {}).get("tier"),
                    "fragment": (item.get("source") or {}).get("fragment"),
                })

    plan = result.get("article_plan") or {}
    source_validation = result.get("validation") or {}
    package = {
        "schema_version": 1,
        "package_type": "professional_review_package",
        "label": label,
        "status": {
            "professional_review": "pending",
            "named_approvals": [],
            "real_professional_approvals": 0,
            "clinical_review_complete": False,
            "automatic_publication_allowed": False,
            "ai_precheck_is_approval": False,
            "publishable_without_human_approval": False,
            "note": "本包只是待审材料；没有具名审核人签字前，状态必须保持 pending。",
        },
        "article": {
            "topic": plan.get("topic"),
            "audience": plan.get("audience"),
            "length_type": length_type or result.get("length_type") or "",
            "pipeline_version": result.get("pipeline_version"),
            "source_gate_pass": source_validation.get("pass"),
            "word_count": len(article),
        },
        "source": {
            "result_path": str(result_path),
            "result_sha256": _sha256_file(result_path),
        },
        "hashes": {
            "original_article_sha256": _sha256_text(original_article),
            "normalized_article_sha256": _sha256_text(article),
            "evidence_sha256": _sha256_json(records),
            "claim_ledger_sha256": _sha256_json(ledger),
            "chart_material_sha256": _sha256_json(chart_report),
            "claim_binding_scope": binding.get("scope"),
            "claim_binding_article_sha256": binding.get("article_sha256"),
            "review_packet_sha256": _sha256_json(binding["review_packet"]),
        },
        "original_vs_normalized": {
            "changed": original_article != article,
            "normalization_steps": {
                "tag_repairs": normalized["tag_repairs"],
                "core_chart_transformed": (normalized["core_chart_report"] or {}).get("transformed", 0),
                "chart_shape_repaired": (normalized["chart_shape_report"] or {}).get("repaired", 0),
                "chart_deixis_fixed": (normalized["chart_shape_report"] or {}).get("deixis_fixed", 0),
                "headings_renumbered": (normalized["heading_renumber_report"] or {}).get("renumbered", 0),
            },
            "rule": "审核对象是 normalized_article；若再修订，必须重新导出本包并重新审核。",
            "original_article": original_article,
            "normalized_article": article,
        },
        "scope_and_visibility": {
            "source_gate_pass_note": (
                "source_gate_pass 是产物当时的判定；归一化后的确定性校验见 normalized_gate，"
                "两者不可混读。"
            ),
            "normalized_gate": {
                "hard_fail": binding["hard_fail"],
                "counts": binding["counts"],
                "coverage": binding["coverage"],
            },
            "machine_bound_claims": binding["counts"]["machine_bound"],
            "evidence_needing_claims": binding["counts"]["evidence_needing_claims"],
            "coverage_ratio": binding["coverage"]["ratio"],
            "core_claims_in_ledger": len((ledger.get("claims") or [])),
            "hard_fail": binding["hard_fail"],
            "statement": (
                "机器绑定只覆盖已配置的核心论断，不等于全文已核实；"
                "未绑定段落仍需人工逐条判断。"
            ),
            "public_evidence_counts": {view: len(rows) for view, rows in by_view.items()},
            "public_evidence_by_view": by_view,
        },
        "references": binding.get("references") or [],
        "review_packet": {
            "items": review_items,
            "counts": binding["review_packet"].get("counts") or {},
            "ai_precheck_is_not_approval": True,
        },
        "tier_consistency": binding.get("tier_consistency") or {},
        "approvals": [],
        "review_record_schema": {
            "where": "article_review_ledger（kind=human_review）",
            "required_fields": {
                "reviewer": "具名审核人（不得由脚本或 AI 代填）",
                "reviewed_at": "审核时间（服务端写入）",
                "payload_hash": "受审候选的内容哈希（与 candidate_payload_hash 比对）",
                "granularity": "per_paragraph / note_only",
                "items_json": "逐条结论（accepted/rejected + comment）",
                "note": "整篇审核意见",
            },
            "publish_gate": (
                "发布要求 review_status=approved、technical_status=passed、"
                "审核哈希与当前候选一致、且存在 human_review 通过记录。"
            ),
            "on_content_change": "候选内容变化后旧批准失效（review_status=stale），必须重新审核。",
        },
        "declarations": [
            "本包不包含、也不得包含审核人签名或批准意见。",
            "AI 预审只作为材料，不能替代专业审核，也不能触发发布。",
            "真实专业审核通过数：0。",
        ],
    }
    return package


def main() -> int:
    parser = argparse.ArgumentParser(description="导出单篇专业审核包（不调用模型）")
    parser.add_argument("result", help="artifacts/task-XX/result.json")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--label", default=None, help="包标识，默认用 result.json 的父目录名")
    parser.add_argument("--length-type", default="", help="本次候选篇幅：short/medium/long")
    args = parser.parse_args()

    result_path = Path(args.result).resolve()
    if not result_path.is_file():
        print(f"产物不存在：{result_path}")
        return 2
    label = args.label or result_path.parent.name
    package = build_package(result_path, label, args.length_type)

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"review-package-{label}.json"
    text = json.dumps(package, ensure_ascii=False, indent=2)
    payload = (text + "\n").encode("utf-8")
    out_path.write_bytes(payload)
    # 边车哈希必须对应用户拿到的**文件字节**（含结尾换行），否则无法校验。
    sha = hashlib.sha256(payload).hexdigest()
    (out_dir / f"review-package-{label}.json.sha256").write_text(
        f"{sha}  review-package-{label}.json\n", encoding="utf-8")

    print(f"审核包：{out_path}")
    print(f"sha256：{sha}")
    print(f"状态：pending（具名审批 0；不得据此发布）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
