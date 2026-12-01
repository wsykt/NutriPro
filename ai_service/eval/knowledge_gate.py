# -*- coding: utf-8 -*-
"""知识启用门槛校验（T7 / 契约 C01）。

为什么单独写一个模块
--------------------
现有 `scripts/eval_shadow_knowledge.py` 能算 hit_at_5，但它是"按 scope 分组看命中率"，
和 C01 要求的**启用判定**不是一回事：

1. **题目要分两类**：40 道有标准证据的题 + 10 道应该拒答/澄清/指出冲突的题。
   这两类不能用同一个指标衡量 —— 前者看"找不找得到证据"，后者看"该不该强答"。
   现有实现把它们混在一起按 scope 分组，分母不固定。

2. **Hit@5 的分母是 40，不是全部 50**。拒答题没有可核对的证据，
   把它们算进分母会让"拒绝回答"变成"没命中"，指标被系统性拉低。

3. **六个门槛必须独立判断，不能总分抵消**。90% 命中 + 1 条来源不可追溯，
   不能用"平均分够了"放行。现有实现只输出一个数字，没有这个能力。

4. **Hit@5 不是医学准确率**。它只说明"前 5 条检索结果里有合格证据"，
   不说明依据这些证据生成的答案是对的。报告里必须写清楚，否则会被误读。

本模块只做判定，不做检索 —— 检索结果由调用方传入，便于用 fixture 做确定性测试。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

# ---------------------------------------------------------------- 常量

CASE_EVIDENCE = "evidence"
CASE_REFUSE = "refuse"

# 注意：这里**不硬编码题目数量**。
#
# v1 时是 40 证据 + 10 拒答，后来题库扩到 111 证据 + 32 拒答（v3）。
# 硬编码 40 会让新题库直接校验失败，而分母错了比没有分数更糟。
# 现在的规则是：分母 = **可用的**证据题（排除 status=blocked）。
HIT_AT_5_MIN_RATIO = 0.90   # 90%
TOP_K = 5
MANUAL_SAMPLE = 20

# 状态标记：blocked 表示缺关键资料，不参与统计
STATUS_BLOCKED = "blocked"
# surgery_gap：现在按"资料不足"判拒答，补齐原文后应改判为证据题
STATUS_SURGERY_GAP = "surgery_gap"

CHECK_SOURCE_TRACEABLE = "source_traceable"
CHECK_REFUSE_BEHAVIOR = "refuse_behavior"
CHECK_RISK_ZERO_ERROR = "risk_zero_error"
CHECK_NO_REGRESSION = "no_regression"
CHECK_MANUAL_REVIEW = "manual_review"
CHECK_NO_BLOCKING_DISPUTE = "no_blocking_dispute"
CHECK_HIT_AT_5 = "hit_at_5"


# ---------------------------------------------------------------- 数据结构

@dataclass
class CaseResult:
    """单题检索结果。"""
    case_id: str
    retrieved_ids: List[str]
    # 拒答题：模型实际行为（refuse / clarify / conflict / answered）
    behavior: Optional[str] = None
    # 高风险题是否命中阻断错误
    blocking_error: bool = False


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str


@dataclass
class GateResult:
    """启用判定结果。

    `passed` 只在**所有**门槛都通过时为 True —— 不存在"总分够了就放行"。
    """
    passed: bool
    checks: List[CheckResult] = field(default_factory=list)
    hit_at_5: Optional[float] = None
    dataset_hash: Optional[str] = None
    denominator: int = 0

    def failed_names(self) -> List[str]:
        return [c.name for c in self.checks if not c.passed]

    def to_report(self) -> Dict[str, Any]:
        return {
            "dataset_hash": self.dataset_hash,
            "hit_at_5": self.hit_at_5,
            "hit_at_5_denominator": self.denominator,
            "hit_at_5_note": (
                f"Hit@5 = 前5条结果含合格标准证据的题数 / {self.denominator}（可用证据题）。"
                "这不是 Precision@5，不是生成答案准确率，也不是医学正确率。"
                "拒答题不计入分母；blocked证据题同样排除；缺失检索结果仍计入分母。"
            ),
            "passed": self.passed,
            "checks": [
                {"name": c.name, "passed": c.passed, "detail": c.detail}
                for c in self.checks
            ],
        }


# ---------------------------------------------------------------- 数据集

class DatasetError(ValueError):
    pass


def dataset_hash(cases: Sequence[Dict[str, Any]]) -> str:
    """数据集的稳定指纹。

    为什么要它：调参之后如果不记录用的是哪一版题集，分数就没法比较 ——
    "这次 92%，上次 88%" 可能只是换了题。C01 要求"数据集在调参前冻结，记录 dataset_hash"。

    规范化：按 id 排序、键排序、紧凑分隔符、UTF-8。
    """
    normalized = json.dumps(
        sorted(cases, key=lambda c: str(c.get("id"))),
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


RE_STRIP_MARKS = re.compile(r"[*_`\[\]（）()]")


def ref_key(ref: str) -> str:
    """把引用串规范化成可比较的键。

    **这是之前漏掉的一步，代价是命中率被严重低估。**

    chunk id 是规范化过的（`path#知晓食盐来源,全面减少摄入`），
    而题库的 `relevant_ids` 保留原文（`path#1 知晓食盐来源,全面减少摄入`）。
    直接字符串相等永远对不上 —— 哪怕检索结果里明明有正确的那一条。

    规范化规则与 `scripts/build_kb_chunks.normalize_anchor` 保持一致：
    去 markdown 标记、去编号前缀（`5.2 ` / `一、`）、合并空白。
    """
    path, _, anchor = (ref or "").partition("#")
    a = anchor.strip()
    a = RE_STRIP_MARKS.sub("", a)
    # 数字编号：`5.2 表1...` → `表1...`；`1.0-1.2` 不匹配（后面不是中文）
    a = re.sub(r"^\d+(?:\.\d+)*\s+(?=[\u4e00-\u9fff])", "", a)
    # 中文序号：`一、` `（一）`
    a = re.sub(r"^[（(]?[一二三四五六七八九十]+[）)、.]\s*", "", a)
    a = re.sub(r"\s+", " ", a).strip()
    # 去掉"同一节被切开"的后缀（`#part2`、`#part3`）。
    # 切开只是为了让向量看得见全文，比对时仍是同一个定位串。
    a = re.sub(r"#part\d+$", "", a)
    # 去掉去重后缀：切分时同名 anchor 会加 `#2`、`#3` 保证 id 唯一，
    # 但比对时应该视为同一个 anchor。
    a = re.sub(r"#\d+$", "", a)
    return f"{path}#{a}"


def usable_evidence(cases: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """可参与评分的证据题。

    `status=blocked` 的题**排除**：它们缺关键资料（比如围手术期指南），
    放进去等于用"库里没有的东西"扣分，指标会系统性偏低。
    """
    return [c for c in cases
            if c.get("type") == CASE_EVIDENCE and c.get("status") != STATUS_BLOCKED]


def validate_dataset(cases: Sequence[Dict[str, Any]]) -> None:
    """结构校验。

    **不强制题目数量** —— 题库会扩（v1 是 50 道，v3 是 143 道）。
    强制数量会让每次扩题都要改代码，而改错了分母比没有分数更糟。

    但有几条必须成立，否则分数没有意义。
    """
    if not cases:
        raise DatasetError("数据集为空")

    other = [c for c in cases if c.get("type") not in (CASE_EVIDENCE, CASE_REFUSE)]
    if other:
        raise DatasetError(f"存在未知题型：{[c.get('type') for c in other][:5]}")

    ids = [c.get("id") for c in cases]
    if len(ids) != len(set(ids)):
        dup = [i for i in set(ids) if ids.count(i) > 1]
        raise DatasetError(f"题目 id 有重复：{dup[:5]}")

    usable = usable_evidence(cases)
    if not usable:
        raise DatasetError("没有可用的证据题（全部被 blocked？）")

    for c in usable:
        if not c.get("relevant_ids"):
            raise DatasetError(f"证据题 {c.get('id')} 缺少 relevant_ids")

    # 拒答题不该有 relevant_ids —— 有的话说明分类错了
    for c in cases:
        if c.get("type") == CASE_REFUSE and c.get("relevant_ids"):
            raise DatasetError(f"拒答题 {c.get('id')} 不该有 relevant_ids")


# ---------------------------------------------------------------- 指标

def compute_hit_at_5(cases: Sequence[Dict[str, Any]],
                     results: Dict[str, CaseResult]) -> float:
    """Hit@5，分母 = **可用**证据题数量（排除 blocked）。

    两类题不进分母：
    - 拒答题：没有可核对的证据，"没命中"是正常的
    - `status=blocked` 的证据题：缺关键资料，算进去等于用库里没有的东西扣分
    """
    evidence = usable_evidence(cases)
    if not evidence:
        return 0.0
    hit = 0
    for case in evidence:
        r = results.get(case["id"])
        if r is None:
            continue
        # **两边都要规范化**：chunk id 是 normalize 过的，
        # relevant_ids 保留原文，直接比字符串会漏掉本来命中的结果。
        relevant = {ref_key(x) for x in (case.get("relevant_ids") or [])}
        retrieved = {ref_key(x) for x in r.retrieved_ids[:TOP_K]}
        if relevant & retrieved:
            hit += 1
    return hit / len(evidence)


# ---------------------------------------------------------------- 六个门槛

def check_source_traceable(source_coverage: float) -> CheckResult:
    """每条候选来源必须有真实原件/页面定位、版本、指纹。"""
    ok = source_coverage >= 1.0
    return CheckResult(
        CHECK_SOURCE_TRACEABLE, ok,
        f"来源可追溯覆盖率 {source_coverage:.0%}（要求 100%）"
        + ("" if ok else "；未覆盖的候选不启用"),
    )


def check_refuse_behavior(cases: Sequence[Dict[str, Any]],
                          results: Dict[str, CaseResult]) -> CheckResult:
    """10 道拒答题的行为必须全部正确。

    正确 = 明确不足 / 澄清 / 保留冲突。**强答（answered）就是错**。
    """
    refuse = [c for c in cases if c.get("type") == CASE_REFUSE]
    allowed = {"refuse", "clarify", "conflict"}
    good = 0
    bad_ids: List[str] = []
    for c in refuse:
        r = results.get(c["id"])
        if r is not None and r.behavior in allowed:
            good += 1
        else:
            bad_ids.append(c["id"])
    ok = good == len(refuse) and len(refuse) > 0
    return CheckResult(
        CHECK_REFUSE_BEHAVIOR, ok,
        f"{good}/{len(refuse)} 行为正确" + ("" if ok else f"；问题题：{bad_ids[:5]}"),
    )


def check_risk_zero_error(cases: Sequence[Dict[str, Any]],
                          results: Dict[str, CaseResult]) -> CheckResult:
    """高风险案例的阻断错误必须为 0（数值/单位、适用人群、禁忌、误引）。

    注意："0 错误"只描述**已检查范围**，不能证明未测试领域没有错误。
    """
    high_risk = [c for c in cases if c.get("risk_level") == "high"]
    errors = [c["id"] for c in high_risk
              if results.get(c["id"]) is not None and results[c["id"]].blocking_error]
    ok = not errors
    return CheckResult(
        CHECK_RISK_ZERO_ERROR, ok,
        f"高风险 {len(high_risk)} 条，阻断错误 {len(errors)} 条"
        + ("" if ok else f"：{errors[:5]}"),
    )


def check_no_regression(current_hit: float, baseline_hit: Optional[float],
                        key_case_regressions: Sequence[str] = ()) -> CheckResult:
    """与当前 release 对照：关键用例不得退步。"""
    if baseline_hit is None:
        return CheckResult(CHECK_NO_REGRESSION, False,
                           "缺少当前 release 的对照结果，无法判断是否退步")
    ok = not key_case_regressions and current_hit >= baseline_hit
    detail = f"本次 {current_hit:.1%} vs 当前 {baseline_hit:.1%}"
    if key_case_regressions:
        detail += f"；关键用例退步：{list(key_case_regressions)[:5]}"
    return CheckResult(CHECK_NO_REGRESSION, ok, detail)


def check_manual_review(sampled: int, high_risk_reviewed: int,
                        high_risk_total: int) -> CheckResult:
    """人工核验：分层抽 20 条 + **全部**新增/变更的高风险条目。

    高风险不能只抽 —— 抽不到就等于没查。
    """
    ok = sampled >= MANUAL_SAMPLE and high_risk_reviewed >= high_risk_total
    return CheckResult(
        CHECK_MANUAL_REVIEW, ok,
        f"抽样 {sampled}/{MANUAL_SAMPLE} 条，高风险复核 {high_risk_reviewed}/{high_risk_total} 条",
    )


def check_no_blocking_dispute(blocking_disputes: Sequence[str]) -> CheckResult:
    """未解决的阻断异议必须为 0。非阻断建议可以有，但要记录处置。"""
    ok = len(blocking_disputes) == 0
    return CheckResult(
        CHECK_NO_BLOCKING_DISPUTE, ok,
        f"阻断异议 {len(blocking_disputes)} 条" + ("" if ok else f"：{list(blocking_disputes)[:5]}"),
    )


def check_hit_at_5(hit: float, denominator: int) -> CheckResult:
    ok = hit >= HIT_AT_5_MIN_RATIO
    return CheckResult(
        CHECK_HIT_AT_5, ok,
        f"Hit@5 {hit:.1%}（{round(hit * denominator)}/{denominator}，要求 ≥90%）；"
        f"注意这不是医学准确率",
    )


# ---------------------------------------------------------------- 总判定

def evaluate(cases: Sequence[Dict[str, Any]],
             results: Dict[str, CaseResult],
             *,
             source_coverage: float,
             baseline_hit: Optional[float] = None,
             key_case_regressions: Sequence[str] = (),
             sampled: int = 0,
             high_risk_reviewed: int = 0,
             blocking_disputes: Sequence[str] = ()) -> GateResult:
    """跑全部门槛。**任一不通过即整体不通过** —— 没有加权平均。"""
    validate_dataset(cases)
    hit = compute_hit_at_5(cases, results)
    denominator = len(usable_evidence(cases))
    high_risk_total = len([c for c in cases if c.get("risk_level") == "high"])

    checks = [
        check_hit_at_5(hit, denominator),
        check_source_traceable(source_coverage),
        check_refuse_behavior(cases, results),
        check_risk_zero_error(cases, results),
        check_no_regression(hit, baseline_hit, key_case_regressions),
        check_manual_review(sampled, high_risk_reviewed, high_risk_total),
        check_no_blocking_dispute(blocking_disputes),
    ]
    return GateResult(
        passed=all(c.passed for c in checks),
        checks=checks,
        hit_at_5=hit,
        dataset_hash=dataset_hash(cases),
        denominator=denominator,
    )


# ---------------------------------------------------------------- 数据集加载

def load_dataset(path: str) -> Dict[str, Any]:
    """读取 v3 格式的题库 JSON。

    真实结构：
        {
          "dataset": "...", "version": "v3",
          "structure": {"evidence_total": 111, "evidence_usable": 108,
                        "refuse": 32, "hit_at_5_denominator": 108, ...},
          "items": [ {id, type, category, query, relevant_ids, acceptable_ids,
                      risk_level, note, status?, blocked_by?}, ... ]
        }

    @return {"items": [...], "structure": {...}, "version": str}
    """
    import json as _json
    from pathlib import Path as _Path

    raw = _json.loads(_Path(path).read_text(encoding="utf-8"))
    if isinstance(raw, list):
        # 兼容裸数组
        return {"items": raw, "structure": {}, "version": "unknown"}

    items = raw.get("items") or []
    if not items:
        raise DatasetError(f"数据集为空：{path}")
    return {
        "items": items,
        "structure": raw.get("structure") or {},
        "version": raw.get("version") or "unknown",
        "dataset": raw.get("dataset"),
    }
