# -*- coding: utf-8 -*-
"""膳食纤维 19 条论断复核基线的离线自检（零模型、零网络、零写库）。

运行：
    cd ai_service && python3 eval/guard/check_fiber_claim_review.py

检查内容：
1. 基线自身一致性（19 条、10 退回 / 9 待审、12/6/1 机器分桶、用途与签字全待审）；
2. 逐条发现码与 ``fiber_claims_v1.labels.jsonl`` 完全一致；
3. 优先项（跨页、开区间图表、标题措辞、第17条前提、摘要范围外结论）均有确定性发现；
4. 文本驱动规则能复现同样的问题，且合规改写不会误报；
5. 冻结门禁固定拒绝，医学/发布签字不会被程序代签。
"""
from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# 离线自检不启动服务，也不安装运行期依赖；用轻量包壳绕过
# generations/__init__ 与 guardrails/__init__ 的重依赖导入。
for package, sub in (("guardrails", ROOT / "guardrails"),
                     ("generations", ROOT / "generations")):
    if package not in sys.modules:
        shell = types.ModuleType(package)
        shell.__path__ = [str(sub)]
        sys.modules[package] = shell

rules = _load("guardrails.article_claim_review",
              ROOT / "guardrails/article_claim_review.py")
review = _load("generations.article_claim_review",
               ROOT / "generations/article_claim_review.py")

build_review_packet = review.build_review_packet
freeze_guard = review.freeze_guard
load_profile = review.load_profile
validate_profile = review.validate_profile

CODE_CHART_TITLE = rules.CODE_CHART_TITLE
CODE_SPECIALIST = rules.CODE_SPECIALIST
CODE_SCOPE = rules.CODE_SCOPE
abstract_scope_overreach = rules.abstract_scope_overreach
chart_title_row_mismatch = rules.chart_title_row_mismatch
specialist_condition_missing = rules.specialist_condition_missing

LABELS = Path(__file__).with_name("fiber_claims_v1.labels.jsonl")


def fail(message: str) -> None:
    print(f"FAIL {message}")
    raise SystemExit(1)


def main() -> None:
    profile = load_profile()
    errors = validate_profile(profile)
    if errors:
        fail("基线校验失败：" + "；".join(errors))
    print("PASS 基线校验：19 条、10 退回 / 9 待审、12/6/1 分桶")

    packet = build_review_packet(profile)
    summary = packet["summary"]
    if summary["claims_total"] != 19:
        fail(f"复核包论断数应为 19，实际 {summary['claims_total']}")
    if summary["editorial_rejected"] != 10 or summary["editorial_pending"] != 9:
        fail("复核包 10 退回 / 9 待审不一致")
    if summary["usage_approved"] != 0:
        fail("待审基线下不应存在已批用途")
    if summary["medical_signed"] != 0 or summary["publication_signed"] != 0:
        fail("待审基线下不应存在已签字的医学/发布审核")
    print("PASS 复核包：用途与签字全部待审，程序未代签")

    rows = {row["claim_id"]: row for row in packet["claims"]}
    labels = [json.loads(line) for line in LABELS.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(labels) != 19:
        fail(f"标签数应为 19，实际 {len(labels)}")
    mismatches = []
    for label in labels:
        row = rows.get(label["claim_id"])
        if row is None:
            mismatches.append(f"{label['claim_id']} 不在复核包")
            continue
        if row["editorial_status"] != label["editorial_status"]:
            mismatches.append(f"{label['claim_id']} 编辑状态 {row['editorial_status']} != {label['editorial_status']}")
        if row["machine_bucket"] != label["machine_bucket"]:
            mismatches.append(f"{label['claim_id']} 机器分桶 {row['machine_bucket']} != {label['machine_bucket']}")
        if set(row["finding_codes"]) != set(label["expected_codes"]):
            mismatches.append(
                f"{label['claim_id']} 发现码 {sorted(row['finding_codes'])} != {sorted(label['expected_codes'])}")
    if mismatches:
        fail("逐条标签不一致：\n  " + "\n  ".join(mismatches))
    print("PASS 逐条发现码与标签 19/19 一致")

    priority = {item["index"]: item for item in packet["priority_claims"]}
    required = {2: "claim_citation_missing", 3: "claim_abstract_scope_overreach",
                9: "claim_source_page_span_not_unique",
                12: "claim_source_page_span_not_unique",
                14: "chart_title_row_mismatch",
                17: "claim_specialist_condition_missing",
                19: "claim_abstract_scope_overreach"}
    for index, code in required.items():
        if index not in priority or code not in priority[index]["finding_codes"]:
            fail(f"优先项第{index}条缺少 {code}")
    print("PASS 优先项：跨页、开区间/标题、第17条前提、摘要范围外结论均已标注")

    chart_article = """```chart
type: range
title: 成人肥胖人群每日谷薯类与蔬果摄入区间
unit: g
basis: 每日
source: 成人肥胖食养指南（2024年版）第13页
谷薯总量 | 150 | 300
全谷物和杂豆 | 50 | 150
薯类 | 50 | 100
新鲜蔬菜 | 300 | 500
```"""
    chart_codes = {item["code"] for item in chart_title_row_mismatch(chart_article)}
    if CODE_CHART_TITLE not in chart_codes:
        fail("文本规则未识别“标题写蔬果但无水果行”")
    compliant_chart = chart_article.replace("与蔬果", "与蔬菜")
    if chart_title_row_mismatch(compliant_chart):
        fail("标题与数据行一致的图表被误报")

    bad_specialist = "糖尿病人群可以规律进餐、合理加餐，提高膳食纤维摄入。"
    if CODE_SPECIALIST not in {item["code"] for item in specialist_condition_missing(bad_specialist)}:
        fail("文本规则未识别缺少血糖前提的加餐建议")
    good_specialist = "糖尿病人群应依据血糖波动和低血糖风险安排加餐。"
    if specialist_condition_missing(good_specialist):
        fail("带血糖前提的加餐建议被误报")

    bad_scope = "【#SUMMARY_ALL#】\n普通成年人的统一目标与长期结局仍属未决问题。\n"
    if CODE_SCOPE not in {item["code"] for item in abstract_scope_overreach(bad_scope)}:
        fail("文本规则未识别摘要里的范围外结论")
    good_scope = "【#SUMMARY_ALL#】\n本稿证据包未覆盖普通成年人的统一目标与长期结局。\n"
    if abstract_scope_overreach(good_scope):
        fail("已限定为本稿证据覆盖的句子被误报")
    print("PASS 文本规则：可复现标题/前提/范围问题，合规改写不误报")

    guard = freeze_guard(packet)
    if guard["allowed"] or guard["automatic_signing"]:
        fail("冻结门禁不应放行或允许自动签字")
    for blocker in ("CLAIM_USAGE_NOT_APPROVED", "MEDICAL_REVIEW_PENDING", "PUBLICATION_REVIEW_PENDING"):
        if blocker not in guard["blockers"]:
            fail(f"冻结门禁缺少阻断项 {blocker}")
    if packet["ready_to_freeze"]:
        fail("复核包不应标记 ready_to_freeze")
    print("PASS 冻结门禁：用途未批、签字未完成时固定拒绝")

    print("ALL PASS 膳食纤维 19 条论断复核基线自检通过（模型调用 0 次）")


if __name__ == "__main__":
    main()
