# -*- coding: utf-8 -*-
"""用同一批已保存产物重放确定性闸门（不调用任何模型）。

为什么需要这个脚本
------------------
连续任务测评里，"前后通过数"如果靠重新生成来对比，差异会同时包含
模型随机性与代码改动，无法归因。本脚本固定输入（`artifacts/task-XX/result.json`
里已保存的正文与证据），只重跑**确定性校验**，因此前后差异只可能来自
校验/归一化代码的改动，适合用来验证"某条失分到底是误判还是真缺陷"。

三列口径（2026-11-14 起）
------------------------
- 原判定：产物里保存的 `validation.pass`（当时那一版代码的结果）
- 仅闸门：对**原始正文**只跑闸门（闸门5 → stage3 → 统计比例证据），
  不做任何归一化。用来证明"闸门没有被放宽"——旧直线仍会被拦下。
- 归一化+闸门：先跑生成侧归一化链路（标签笔误 → 图表格式 → 核心论断图表
  → 退化 range 图改写 → 争议区编号），再跑**同一套闸门**。
  两列之差就是"改在生成层"带来的效果。

归一化链路与 `pipeline_v32.run_pipeline` 尾部一致，跳过所有模型步骤。

用法：
    python scripts/replay_validation.py test_results/wp03-live-20261113
    python scripts/replay_validation.py test_results/wp03-live-20261113 --json replay.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

AI_SERVICE_DIR = Path(__file__).resolve().parent.parent
if str(AI_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE_DIR))

import pipeline_v32 as pipeline  # noqa: E402
from services.article_evidence import unsupported_percentages  # noqa: E402
from services.article_claim_binding import bind_article_claims  # noqa: E402
from services.article_claims import check_core_claim_charts  # noqa: E402
from services.food_evidence import check_article_food_charts  # noqa: E402


def _load_artifacts(out_dir: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for path in sorted(out_dir.glob("artifacts/task-*/result.json")):
        with path.open("r", encoding="utf-8") as handle:
            result = json.load(handle)
        rows.append({"task": path.parent.name, "result": result})
    return rows


def _evidence_records(result: Dict[str, Any]) -> List[Dict[str, Any]]:
    evidence = result.get("evidence") or {}
    return list(evidence.get("kb_cards") or []) + list(evidence.get("web_materials") or [])


def _run_gates(article: str, records: List[Dict[str, Any]],
               claim_ledger: Dict[str, Any] = None,
               food_dataset: Dict[str, Any] = None,
               with_claim_binding: bool = True):
    """只跑确定性闸门；返回 (validation, 缺失引用编号)

    与 `run_pipeline` 尾部的闸门集合对齐：闸门5 → stage3（含图表/结构与
    图表板块归属）→ 核心论断图表 → 食物证据 → 统计比例证据 → 论断绑定/三档一致。

    `with_claim_binding=False` 用来重放"改动前"的闸门集合，从而把
    "新增校验造成的通过数变化"与"生成侧归一化造成的通过数变化"分开。
    """
    evidence_texts = [str(card.get("content") or "") for card in records]
    article, gate5 = pipeline.gate5_reference_audit(article)
    validation = pipeline.stage3_validate(article, False, "", {})
    core_chart_errors = check_core_claim_charts(article, claim_ledger or {})
    validation["core_claim_chart_errors"] = core_chart_errors
    if core_chart_errors:
        validation["pass"] = False
        validation.setdefault("chart_errors", []).extend(core_chart_errors)
    food_errors = check_article_food_charts(article, food_dataset or {})
    validation["food_evidence_errors"] = food_errors
    if food_errors:
        validation["pass"] = False
        validation.setdefault("chart_errors", []).extend(food_errors)
    unsupported = unsupported_percentages(article, evidence_texts)
    if unsupported:
        validation["pass"] = False
        validation.setdefault("structure_errors", []).append(
            "统计比例缺少本次检索证据支持：" + ", ".join(unsupported))
    if gate5.get("missing_citations"):
        validation["pass"] = False
        validation.setdefault("structure_errors", []).append("正文引用缺少对应参考文献")

    if not with_claim_binding:
        return validation, gate5.get("missing_citations") or []

    binding = bind_article_claims(article, records, claim_ledger or {})
    hard_codes = sorted({item["code"] for item in binding["findings"]
                         if item["severity"] == "hard_fail"})
    validation["claim_binding_summary"] = {
        "counts": binding["counts"], "coverage": binding["coverage"],
        "hard_fail": binding["hard_fail"], "hard_codes": hard_codes,
        "public_evidence_count": len(binding["public_evidence"]),
    }
    validation["_claim_binding"] = binding
    if binding["hard_fail"]:
        validation["pass"] = False
        validation.setdefault("structure_errors", []).append(
            "论断与来源绑定失败：" + "、".join(hard_codes))
    # 缺引用只进人工审核清单，不判硬失败（与 pipeline_v32 口径一致，依据 docs/200：
    # 段落内没有角标是编辑规范问题，不是事实错误；发布门禁仍要求逐条人工决定）。
    return validation, gate5.get("missing_citations") or []


def normalize_article_for_replay(article: str, claim_ledger: Dict[str, Any]) -> Dict[str, Any]:
    """生成侧归一化链路（与 run_pipeline 尾部同序），记录每一步改了什么"""
    article, tag_repairs = pipeline.repair_tag_typos(article)
    article = pipeline.normalize_article(article)
    article, core_report = pipeline.normalize_core_claim_charts(article, claim_ledger or {})
    article, shape_report = pipeline.repair_degenerate_range_charts(article)
    article, deixis_fixed = pipeline.fix_dangling_chart_deixis(article)
    shape_report["deixis_fixed"] = deixis_fixed
    article, heading_report = pipeline.renumber_debate_headings(article)
    return {
        "article": article,
        "tag_repairs": tag_repairs,
        "core_chart_report": core_report,
        "chart_shape_report": shape_report,
        "heading_renumber_report": heading_report,
    }


def replay_one(result: Dict[str, Any]) -> Dict[str, Any]:
    """返回同一份产物的「仅闸门」与「归一化+闸门」两种结果"""
    article = result.get("article") or ""
    records = _evidence_records(result)

    gate_only, _ = _run_gates(article, records,
                              result.get("claim_ledger") or {},
                              result.get("food_dataset") or {})
    normalized = normalize_article_for_replay(article, result.get("claim_ledger") or {})
    before_replay, _ = _run_gates(normalized["article"], records,
                                  result.get("claim_ledger") or {},
                                  result.get("food_dataset") or {},
                                  with_claim_binding=False)
    after, missing_citations = _run_gates(normalized["article"], records,
                                          result.get("claim_ledger") or {},
                                          result.get("food_dataset") or {})

    reasons: List[str] = []
    reasons += [f"缺标签{tag}" for tag in after.get("missing") or []]
    reasons += list(after.get("chart_errors") or [])
    reasons += list(after.get("structure_errors") or [])
    gate_only_reasons = ([f"缺标签{tag}" for tag in gate_only.get("missing") or []]
                         + list(gate_only.get("chart_errors") or [])
                         + list(gate_only.get("structure_errors") or []))
    binding = after.get("_claim_binding") or {}
    return {
        "gate_only_pass": bool(gate_only.get("pass")),
        "gate_only_reasons": gate_only_reasons,
        "before_replay_pass": bool(before_replay.get("pass")),
        "before_replay_reasons": (list(before_replay.get("chart_errors") or [])
                                  + list(before_replay.get("structure_errors") or [])),
        "pass": bool(after.get("pass")),
        "reasons": reasons,
        "claim_binding_summary": after.get("claim_binding_summary"),
        "hard_codes": (after.get("claim_binding_summary") or {}).get("hard_codes") or [],
        "manual_codes": sorted({item["code"] for item in binding.get("findings") or []
                                if item["severity"] != "hard_fail"}),
        "public_evidence_count": len(binding.get("public_evidence") or []),
        "evidence_completeness": (binding.get("coverage") or {}).get("ratio"),
        "tag_repairs": normalized["tag_repairs"],
        "core_chart_transformed": (normalized["core_chart_report"] or {}).get("transformed", 0),
        "chart_shape_repaired": (normalized["chart_shape_report"] or {}).get("repaired", 0),
        "chart_deixis_fixed": (normalized["chart_shape_report"] or {}).get("deixis_fixed", 0),
        "chart_shape_reasons": [item["reason"] for item in
                                (normalized["chart_shape_report"] or {}).get("items", [])],
        "headings_renumbered": (normalized["heading_renumber_report"] or {}).get("renumbered", 0),
        "missing_citations": missing_citations,
        "unsupported_percentages": after.get("unsupported_percentages") or [],
        "chart_errors": after.get("chart_errors") or [],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="重放已保存产物的确定性闸门")
    parser.add_argument("out_dir", help="测评输出目录（含 artifacts/task-*/result.json）")
    parser.add_argument("--json", help="把逐条结果另存为 JSON")
    args = parser.parse_args()

    out_dir = Path(args.out_dir).resolve()
    rows = _load_artifacts(out_dir)
    if not rows:
        print(f"未找到产物：{out_dir}/artifacts/task-*/result.json")
        return 2

    before_pass = gate_only_pass = before_replay_pass = after_pass = 0
    detail = []
    code_counter = Counter()
    before_code_counter = Counter()
    print(f"{'#':>3} | {'产物原判定':<6} | {'改动前重放':<6} | {'改动后':<6} | 说明")
    print("-" * 110)
    for row in rows:
        result = row["result"]
        before = bool((result.get("validation") or {}).get("pass"))
        after = replay_one(result)
        before_pass += int(before)
        gate_only_pass += int(after["gate_only_pass"])
        before_replay_pass += int(after["before_replay_pass"])
        after_pass += int(after["pass"])
        before_code_counter.update(after["before_replay_reasons"])
        code_counter.update(after["manual_codes"])
        code_counter.update("hard:" + code for code in after["hard_codes"])
        notes = []
        if after["tag_repairs"]:
            notes.append("标签修复：" + "；".join(after["tag_repairs"]))
        if after["core_chart_transformed"]:
            notes.append(f"核心论断图表转证据表{after['core_chart_transformed']}处")
        if after["chart_shape_repaired"]:
            notes.append(f"退化range图转证据表{after['chart_shape_repaired']}处："
                         + "；".join(after["chart_shape_reasons"]))
        if after["headings_renumbered"]:
            notes.append(f"争议区编号重编{after['headings_renumbered']}处")
        if after["chart_errors"]:
            notes.append("图表：" + "；".join(after["chart_errors"]))
        if after["unsupported_percentages"]:
            notes.append("比例无证据：" + ",".join(after["unsupported_percentages"]))
        if after["reasons"] and any(r in after["reasons"] for r in
                                    ("正文引用缺少对应参考文献",)):
            notes.append("引用不闭环")
        summary = after.get("claim_binding_summary") or {}
        if summary:
            counts = summary.get("counts") or {}
            notes.append("论断绑定 {bound}/{total} 可核，引用缺口 {uncited}，公开证据 {public}".format(
                bound=counts.get("machine_bound", 0),
                total=counts.get("evidence_needing_claims", 0),
                uncited=(summary.get("coverage") or {}).get("uncited", 0),
                public=summary.get("public_evidence_count", 0)))
        if after["hard_codes"]:
            notes.append("绑定硬失败：" + "、".join(after["hard_codes"]))
        if not notes:
            notes.append("无问题" if after["pass"] else "未分类")
        topic = (result.get("article_plan") or {}).get("topic") or ""
        print(f"{row['task']:>3} | {'通过' if before else '未过':<6} | "
              f"{'通过' if after['before_replay_pass'] else '未过':<6} | "
              f"{'通过' if after['pass'] else '未过':<6} | {topic} · {'；'.join(notes)}")
        detail.append({"task": row["task"], "topic": topic, "before": before,
                       "before_replay": after["before_replay_pass"],
                       "gate_only_with_new_gate": after["gate_only_pass"],
                       "after": after["pass"],
                       "before_replay_reasons": after["before_replay_reasons"],
                       "claim_binding_summary": after.get("claim_binding_summary"),
                       "hard_codes": after["hard_codes"],
                       "manual_codes": after["manual_codes"],
                       "public_evidence_count": after["public_evidence_count"],
                       "evidence_completeness": after["evidence_completeness"],
                       **{k: after[k] for k in
                       ("reasons", "gate_only_reasons", "tag_repairs", "core_chart_transformed",
                        "chart_shape_repaired", "chart_deixis_fixed", "chart_shape_reasons",
                        "headings_renumbered", "unsupported_percentages",
                        "chart_errors")}})

    print("-" * 110)
    print(f"通过数：产物原判定 {before_pass}/{len(rows)} → 改动前重放 {before_replay_pass}/{len(rows)}"
          f" → 改动后 {after_pass}/{len(rows)}"
          f"（原始正文只跑新闸门 {gate_only_pass}/{len(rows)}）")
    print("改动前失败原因分布：" + ("；".join(f"{code}×{count}" for code, count in
                                              before_code_counter.most_common()) or "无"))
    print("改动后失败/待审原因分布：" + ("；".join(f"{code}×{count}" for code, count in
                                                  code_counter.most_common()) or "无"))
    payload = {"out_dir": str(out_dir), "total": len(rows),
               "before_pass": before_pass, "before_replay_pass": before_replay_pass,
               "gate_only_with_new_gate_pass": gate_only_pass,
               "after_pass": after_pass,
               "before_reason_distribution": dict(before_code_counter),
               "reason_distribution": dict(code_counter), "tasks": detail}
    if args.json:
        Path(args.json).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"逐条结果：{args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
