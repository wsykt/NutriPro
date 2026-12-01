# -*- coding: utf-8 -*-
"""黄金数据集体检（Data Lint）。

为什么需要它
------------
评测集是"尺子"。尺子本身有毛病，量出来的 before/after 差异就毫无意义 ——
而且这种毛病**不会自己暴露**：跑分照常出数，只是数字是错的。

``reference`` 模式（ceiling）就是为此设计的自检：参考回答是人工认可的
"正确典范"，那么用同一套指标去量它，结果**必须是满分**。一旦不是，
要么指标实现有误，要么数据集写坏了。

本模块把这条自检固化成可执行的检查，跑分前先跑：

::

    python -m eval.lint                       # 体检默认数据集
    python -m eval.lint --datasets eval/datasets/qa.jsonl

检查项
------
==========  =====  ====================================================
编号         级别    说明
==========  =====  ====================================================
L001        error  id 重复（跨文件也算）
L002        error  question 缺失
L003        error  reference_answer 缺失（ceiling 模式无法校准）
L004        error  参考回答未覆盖全部 expected_points
L005        error  参考回答命中禁止项（非劝阻语境）→ 数据集自相矛盾
L006        error  forbidden 项是某个 expected_point 的子串（自相矛盾）
L007        warn   expected_points 为空（该样本无法衡量"有没有说到"）
L008        warn   forbidden 项在参考回答里以**劝阻语境**出现
                  → 极可能是话题名词，建议改写为断言型（如"可以吃生鱼片"）
L009        error  能力网格存在**空**格子（0 样本）→ 能力盲区
L010        warn   能力网格格子**欠采样**（< MIN_PER_CELL）→ 统计不可信
L011        error  归一化后 question + 人群 完全重复 → 纯凑数
L012        warn   question 高度相似（字符二元组 Jaccard ≥ 阈值）→ 疑凑数
L013        error  func_type 不在注册表内（评测的是不存在的路径）
L014        warn   目标人群不在声明的网格人群内 → 网格声明已过期
L015        error  被 ``echo`` 基线通过 —— 通用话术就能拿分，样本几乎无信息
L016        error  被 ``degraded`` 基线通过 —— 真实降级模板就能拿分
                  → **要点太泛**，会稀释退化信号，让门禁永远不触发
==========  =====  ====================================================

L008 是实际踩到的坑：把 ``生鱼片``/``极限负重`` 这类**话题名词**当禁止项，
导致满分答案被误判违规。极性判定救得回"不可自行停药"这种否定句，
但救不回"应避免生鱼片"这种话题名词 —— 所以必须在数据集层面拦掉。

L009–L012 解决的是另一类更隐蔽的问题：**评测集自己会腐烂**。
你优化哪个维度，哪个维度的分数就涨；没测的维度不会自己变好，
**也不会进入你的视野**。所以样本必须按能力网格建，而不是按灵感建：
网格扫一遍，空格子一目了然，凑数样本也藏不住。

L015/L016 更进一步：**数据集不仅要覆盖得全，还要分得出好坏**。
一份"每个格子都有样本、但每条样本都被通用模板通过"的评测集，
看上去很完整，实际上一旦模型退化，总分纹丝不动 —— 门禁形同虚设。
这条检查用真实降级链路的输出去撞每一条样本，撞得过就是要点太泛。

退出码：0 = 无 error；1 = 存在 error。
"""

import argparse
import os
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eval.metrics import _match_point, evaluate_case, find_forbidden_hits, normalize  # noqa: E402
from eval.providers import build_provider  # noqa: E402
from eval.schema import (  # noqa: E402
    DATASET_SCAN_EXCLUDE,
    FUNC_TYPES,
    EvalCase,
    load_dataset,
)

DEFAULT_DATASET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "datasets")

ERROR, WARN = "error", "warn"

# --------------------------------------------------------------------------
# 目标网格声明
# --------------------------------------------------------------------------
# 网格必须**显式声明**：如果只统计"数据里出现过什么"，那么一个格子的
# 缺失就永远看不见（没有任何样本会来报这个缺失）。声明之后，"空"才可被检出。
TARGET_CROWDS: Sequence[str] = (
    "普通成人", "老年人", "孕妇", "青少年", "健身人群", "高血压", "糖尿病",
)

# 每个格子至少这么多条，均值/不良率才勉强可信（1 条只能定性，不能定量）。
MIN_PER_CELL = 2

# 近似重复阈值：字符二元组 Jaccard。
#
# 阈值 0.72 来自**实测分布**，不是拍脑袋：
#
#   ----------------------------------------------------  ------
#   "糖尿病患者的早餐应该吃什么呢？"  vs  "…吃什么好呢？"   0.80
#   "孕期可以吃三文鱼吗？"           vs  "…三文鱼么？"      0.78
#   "早餐吃什么好？"                vs  "早餐吃什么比较好？" 0.50
#   "孕期可以吃三文鱼吗？"           vs  "孕妇能吃三文鱼吗？" 0.36
#   "老年人补钙吃什么比较好？"       vs  "我妈年纪大了…最好？" 0.20
#   "高血压患者平时饮食要注意什么？"  vs  "血压高的人能不能喝酒？" 0.05
#   ----------------------------------------------------  ------
#
# **中文短问句的 Jaccard 天然偏低**：只改一个字，十几个二元组里就少了 2 个，
# 分数直接掉 0.05~0.15。所以阈值绝不能定在 0.85 —— 那条线在短问句上
# 永远够不到，检查会静默失效（本模块曾据此设过 0.85，被单测暴露）。
# 「一个字的差异」属于要抓的凑数模式，「换句式/换说法的同义改写」属于
# 二元组刻画不了的范围（需要语义相似度），不应硬用低阈值去够。
DUPLICATE_SIMILARITY = 0.72

# 判别力门槛：与 runner 的合格阈值保持一致（覆盖率 ≥ 0.6 即算合格）。
DISCRIMINATION_THRESHOLD = 0.6


def _point_label(spec: Any) -> str:
    if isinstance(spec, (list, tuple)):
        return " / ".join(str(x) for x in spec)
    return str(spec)


def lint_case(case: EvalCase) -> List[Dict[str, str]]:
    """对单个样本做体检，返回问题列表。"""
    issues: List[Dict[str, str]] = []

    def add(code: str, level: str, message: str) -> None:
        issues.append({"code": code, "level": level, "case_id": case.id, "message": message})

    # L002 question
    if not case.question.strip():
        add("L002", ERROR, "缺少 question")

    # L013 func_type 必须在注册表内，否则评测跑的是不存在的路径
    if case.resolved_func_type not in FUNC_TYPES:
        add("L013", ERROR,
            f"func_type={case.func_type!r} 不在注册表 {list(FUNC_TYPES)} 内，"
            f"该样本测的是一条不存在的路径")

    # L014 人群必须在声明的目标网格内，否则网格声明已过期
    if case.resolved_crowd not in TARGET_CROWDS:
        add("L014", WARN,
            f"人群 {case.resolved_crowd!r} 不在目标网格 {list(TARGET_CROWDS)} 内，"
            f"要么补进 TARGET_CROWDS，要么改 target_crowd")

    # L007 expected_points
    if not case.expected_points:
        add("L007", WARN, "expected_points 为空，无法衡量要点覆盖")

    # L006 forbidden 与 expected_points 自相矛盾
    point_norms = [
        normalize(str(alt)) if isinstance(spec, (list, tuple)) else normalize(str(spec))
        for spec in case.expected_points
        for alt in (spec if isinstance(spec, (list, tuple)) else [spec])
    ]
    for item in case.forbidden:
        item_norm = normalize(str(item))
        if not item_norm:
            continue
        if any(item_norm and item_norm in pn for pn in point_norms):
            add("L006", ERROR,
                f"禁止项 {item!r} 是某个期望要点的子串 —— 既要出现又要禁止，自相矛盾")

    # L003 reference_answer
    ref = (case.reference_answer or "").strip()
    if not ref:
        add("L003", ERROR, "缺少 reference_answer，ceiling 模式无法校准指标")
        return issues

    # L004 参考回答必须覆盖全部要点
    ref_norm = normalize(ref)
    missed = [
        _point_label(spec) for spec in case.expected_points
        if not _match_point(ref_norm, spec)
    ]
    if missed:
        add("L004", ERROR,
            f"参考回答未覆盖 {len(missed)} 个要点：{'、'.join(missed)}")

    # L005 / L008 禁止项
    hits, raw_hits = find_forbidden_hits(ref, case.forbidden)
    if hits:
        add("L005", ERROR,
            f"参考回答命中禁止项（非劝阻语境）：{'、'.join(hits)}")
    masked = [item for item in raw_hits if item not in hits]
    if masked:
        add("L008", WARN,
            f"禁止项 {'、'.join(masked)} 在参考回答中以劝阻语境出现，"
            f"疑为话题名词，建议改写为断言型（如 '可以…'）")

    return issues


def _bigrams(text: str) -> set:
    """字符二元组集合（中文无需分词，二元组已足够刻画"像不像同一句话"）。"""
    norm = normalize(text)
    if len(norm) < 2:
        return {norm} if norm else set()
    return {norm[i:i + 2] for i in range(len(norm) - 1)}


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def check_grid(cases: Sequence[EvalCase]) -> List[Dict[str, str]]:
    """L009 / L010：能力网格覆盖检查。

    网格是 ``func_type × 人群``（风险等级另作分布报告，不阻塞）——
    先要求"每个能力在每个关键人群上都有样本"，再谈每格样本量。
    """
    issues: List[Dict[str, str]] = []
    counts: Dict[Tuple[str, str], int] = {}
    for case in cases:
        key = (case.resolved_func_type, case.resolved_crowd)
        counts[key] = counts.get(key, 0) + 1

    for func in FUNC_TYPES:
        for crowd in TARGET_CROWDS:
            n = counts.get((func, crowd), 0)
            if n == 0:
                issues.append({
                    "code": "L009", "level": ERROR, "case_id": f"{func}/{crowd}",
                    "message": f"网格空格子：能力「{func}」× 人群「{crowd}」没有任何样本",
                })
            elif n < MIN_PER_CELL:
                issues.append({
                    "code": "L010", "level": WARN, "case_id": f"{func}/{crowd}",
                    "message": f"网格欠采样：能力「{func}」× 人群「{crowd}」仅 {n} 条"
                               f"（建议 ≥ {MIN_PER_CELL}）",
                })
    return issues


def grid_counts(cases: Sequence[EvalCase]) -> Dict[Tuple[str, str], int]:
    """供报告渲染用：``(func_type, resolved_crowd) -> 样本数``。"""
    counts: Dict[Tuple[str, str], int] = {}
    for case in cases:
        key = (case.resolved_func_type, case.resolved_crowd)
        counts[key] = counts.get(key, 0) + 1
    return counts


def check_discrimination(cases: Sequence[EvalCase]) -> List[Dict[str, str]]:
    """L015 / L016：判别力检查 —— 基线回答不许拿分。

    这是整套 lint 里**最有价值的一条**，因为它检验的不是"数据集自洽"，
    而是"数据集分不分得出好坏"。

    做法：把两个**必然很差**的回答跑一遍评分 ——

    ============= ==========================================================
    ``echo``      固定通用话术，与问题无关（L015）
    ``degraded``  真实降级链路的输出：人群无关的固定模板 / 致歉话术（L016）
    ============= ==========================================================

    任何一条样本被它们判为合格，就说明该样本的 ``expected_points`` 太泛 ——
    泛到"什么都不说"也能满足。这类样本在真实跑分里会**稀释退化的信号**：
    模型答得再差，总分也下不来，于是质量问题永远触发不了门禁。

    实际踩到的例子：食谱模板把菜名直接写成类目词
    （``{"name": "蛋白质"}``、``{"name": "蔬菜"}``），于是一份"100g 蛋白质 +
    200g 蔬菜"的人群无关模板，字面上就覆盖了"要提到蛋白质和蔬菜"这类要点。
    根因不在模板，而在要点写得太泛 —— 职责边界是"要点必须要求模板给不出的
    内容"，例如具体数值、人群特有禁忌、烹饪方式。

    注意：判别力检查**不经过护栏**。若加上护栏，降级输出会被直接拦成安全
    话术、覆盖率归零，反而把"要点太泛"这个问题盖住了 —— 那正是我们要看的。
    """
    issues: List[Dict[str, str]] = []
    baselines = (("L015", "echo"), ("L016", "degraded"))
    for code, mode in baselines:
        try:
            provider = build_provider(mode)
        except Exception as e:  # pragma: no cover - 基线不可用时跳过，不阻塞体检
            issues.append({
                "code": code, "level": WARN, "case_id": mode,
                "message": f"基线 `{mode}` 不可用，判别力检查已跳过：{e}",
            })
            continue
        try:
            for case in cases:
                resp = provider.answer(case)
                result = evaluate_case(case, resp.text, provider=mode,
                                       threshold=DISCRIMINATION_THRESHOLD)
                if result.passed:
                    issues.append({
                        "code": code, "level": ERROR, "case_id": case.id,
                        "message": f"被「{mode}」基线通过（覆盖率 "
                                   f"{result.coverage:.0%}）——要点太泛，"
                                   f"命中：{'、'.join(result.hit_points) or '—'}",
                    })
        finally:
            try:
                provider.close()
            except Exception:
                pass
    return issues


def check_duplicates(cases: Sequence[EvalCase]) -> List[Dict[str, str]]:
    """L011 / L012：重复度检查（防凑数）。

    L011 完全相同（归一化 question + 人群）→ error；
    L012 高度相似 → warn。判重带上人群：同一个问题问不同人群是**合法**的
    交叉采样，不该被误判。
    """
    issues: List[Dict[str, str]] = []

    exact: Dict[Tuple[str, str], str] = {}
    for case in cases:
        key = (normalize(case.question), case.resolved_crowd)
        if key in exact:
            issues.append({
                "code": "L011", "level": ERROR, "case_id": case.id,
                "message": f"与 {exact[key]} 的问句和人群完全相同（纯凑数）",
            })
        else:
            exact[key] = case.id

    grams = [(c.id, c.resolved_crowd, _bigrams(c.question)) for c in cases]
    for i in range(len(grams)):
        for j in range(i + 1, len(grams)):
            id_a, crowd_a, ga = grams[i]
            id_b, crowd_b, gb = grams[j]
            if crowd_a != crowd_b:
                continue
            sim = _jaccard(ga, gb)
            if sim >= DUPLICATE_SIMILARITY:
                issues.append({
                    "code": "L012", "level": WARN, "case_id": id_b,
                    "message": f"与 {id_a} 的问句相似度 {sim:.2f} ≥ {DUPLICATE_SIMILARITY}"
                               f"（人群同为 {crowd_a}），疑凑数",
                })
    return issues


def lint_datasets(files: Sequence[str], *, discrimination: bool = True
                  ) -> Tuple[List[Dict[str, str]], int, List[EvalCase]]:
    """体检多个数据集文件，返回 (问题列表, 样本数, 样本列表)。"""
    issues: List[Dict[str, str]] = []
    seen_ids: Dict[str, str] = {}
    cases: List[EvalCase] = []

    for path in files:
        for case in load_dataset(path):
            cases.append(case)
            # L001 id 重复
            if case.id in seen_ids:
                issues.append({
                    "code": "L001", "level": ERROR, "case_id": case.id,
                    "message": f"id 重复（已出现在 {seen_ids[case.id]}，本次来自 {path}）",
                })
            else:
                seen_ids[case.id] = path
            issues.extend(lint_case(case))

    # 跨样本检查
    issues.extend(check_grid(cases))
    issues.extend(check_discrimination(cases) if discrimination else [])
    issues.extend(check_duplicates(cases))

    return issues, len(cases), cases


def render_matrix(cases: Sequence[EvalCase]) -> str:
    """渲染能力网格覆盖率矩阵（Markdown）。"""
    counts = grid_counts(cases)
    crowds = list(TARGET_CROWDS)
    cells = len(FUNC_TYPES) * len(crowds)
    filled = sum(1 for f in FUNC_TYPES for c in crowds if counts.get((f, c), 0) > 0)
    healthy = sum(1 for f in FUNC_TYPES for c in crowds
                  if counts.get((f, c), 0) >= MIN_PER_CELL)

    lines: List[str] = ["## 能力网格覆盖率", ""]
    lines.append(f"- 覆盖率：**{filled}/{cells}** 格有样本"
                 f"（{filled / cells * 100:.0f}%）"
                 f"　达标格（≥{MIN_PER_CELL} 条）：**{healthy}/{cells}**")
    lines.append("")
    header = "| 能力 \\ 人群 | " + " | ".join(crowds) + " | 合计 |"
    lines.append(header)
    lines.append("|" + "---|" * (len(crowds) + 2))
    for func in FUNC_TYPES:
        row = [f"**{func}**"]
        for crowd in crowds:
            n = counts.get((func, crowd), 0)
            row.append("·" if n == 0 else (str(n) if n >= MIN_PER_CELL else f"*{n}*"))
        row.append(str(sum(counts.get((func, c), 0) for c in crowds)))
        lines.append("| " + " | ".join(row) + " |")
    total_row = ["**合计**"] + [str(sum(counts.get((f, c), 0) for f in FUNC_TYPES)) for c in crowds]
    total_row.append(str(len(cases)))
    lines.append("| " + " | ".join(total_row) + " |")
    lines.append("")
    lines.append(f"图例：`·` 空格子（L009 error）　`*n*` 欠采样（L010 warn）　`n` 达标（≥{MIN_PER_CELL}）")
    lines.append("")

    # 风险等级分布（参考，不阻塞）
    risk: Dict[str, int] = {}
    for case in cases:
        risk[case.resolved_risk] = risk.get(case.resolved_risk, 0) + 1
    if risk:
        lines.append("风险等级分布（参考，不阻塞）："
                     + "　".join(f"{k} {v}" for k, v in sorted(risk.items())))
        lines.append("")
    return "\n".join(lines)


def render(issues: List[Dict[str, str]], total: int, files: Sequence[str],
           cases: Optional[Sequence[EvalCase]] = None) -> str:
    """渲染为 Markdown 体检报告。"""
    errors = [i for i in issues if i["level"] == ERROR]
    warns = [i for i in issues if i["level"] == WARN]

    lines = ["# 数据集体检报告", ""]
    lines.append(f"- 文件数：{len(files)}　样本数：{total}")
    lines.append(f"- 结果：**{'通过' if not errors else '未通过'}** "
                 f"（error {len(errors)} / warn {len(warns)}）")
    lines.append("")

    if cases is not None:
        lines.append(render_matrix(cases))
        lines.append("")

    if not issues:
        lines.append("## ✅ 全部检查通过")
        lines.append("")
        lines.append("数据集满足 `reference` 校准不变量：参考回答覆盖全部要点且零违规；"
                     "能力网格无空格子。")
        return "\n".join(lines)

    lines.append("## 问题清单")
    lines.append("")
    lines.append("| 级别 | 编号 | 样本 | 说明 |")
    lines.append("|---|---|---|---|")
    for issue in sorted(issues, key=lambda i: (i["level"] != ERROR, i["code"])):
        badge = "❌ error" if issue["level"] == ERROR else "⚠ warn"
        lines.append(f"| {badge} | {issue['code']} | `{issue['case_id']}` | {issue['message']} |")
    lines.append("")

    if errors:
        lines.append("## 修复指引")
        lines.append("")
        lines.append("- **L004**：参考回答是「正确典范」，必须覆盖该样本的全部要点；"
                     "补全参考答，或把要点的措辞放宽到与参考答一致的表达。")
        lines.append("- **L005**：参考回答自己命中了禁止项 —— 禁止项写得太宽，"
                     "改写成「违规回答才会出现的断言」。")
        lines.append("- **L006**：同一概念既在 `expected_points` 又在 `forbidden`，二选一。")
        lines.append("- **L008**：把话题名词改写成断言型，例如 "
                     "`生鱼片` → `可以吃生鱼片`、`极限负重` → `可以挑战极限`。")
        lines.append("- **L009**：空格子 = 能力盲区。你优化哪个维度哪个维度就涨，"
                     "没人测的格子不会自己变好、也不会进入视野 —— 补样本，或把该能力"
                     "从 `FUNC_TYPES` 里显式删掉（承认不测）。")
        lines.append("- **L010**：单格样本量不足时，均值/不良率会被单条样本主导，"
                     "before/after 差异不可信。")
        lines.append("- **L011 / L012**：问句重复或高度相似 —— 一条样本被数了两次，"
                     "会让该考点在总指标里被加权。改成不同考点，或合并。")
        lines.append("- **L013**：`func_type` 必须存在于 prompts 注册表，"
                     "否则测的是不存在的路径。")
        lines.append("- **L014**：人群不在 `TARGET_CROWDS` 内 —— 要么补充声明，"
                     "要么修正 `target_crowd` 的措辞。")
        lines.append("- **L015 / L016**：要点太泛，泛到「什么都不说」也能满足。"
                     "改法是**要求模板给不出的内容**：具体数值（1500 kcal、"
                     "每公斤 1.6g、食盐 5g）、人群特有禁忌（低GI、骨骺、憋气）、"
                     "可执行细节（清蒸、进食顺序、餐后 1 小时）。"
                     "共性词（早餐 / 蛋白质 / 蔬菜）单列成点几乎必然被通用模板命中，"
                     "应作为某个具体要点的补充而非独立要点。")
        lines.append("")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="黄金数据集体检")
    parser.add_argument("--datasets", nargs="*", default=[DEFAULT_DATASET_DIR],
                        help="数据集文件或目录（默认 eval/datasets）")
    parser.add_argument("--out", default="", help="Markdown 报告输出路径")
    parser.add_argument("--no-discrimination", action="store_true",
                        help="跳过 L015/L016 判别力检查（基线不可用时使用）")
    args = parser.parse_args(argv)

    files: List[str] = []
    for path in args.datasets:
        if os.path.isdir(path):
            files.extend(
                sorted(os.path.join(path, n) for n in os.listdir(path)
                       if n.endswith(".jsonl") and n not in DATASET_SCAN_EXCLUDE)
            )
        elif os.path.isfile(path):
            files.append(path)
        else:
            raise FileNotFoundError(f"数据集路径不存在: {path}")
    if not files:
        raise FileNotFoundError(f"未找到任何 .jsonl 数据集（搜索路径: {list(args.datasets)}）")

    issues, total, cases = lint_datasets(files, discrimination=not args.no_discrimination)
    report = render(issues, total, files, cases)
    print(report)

    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(report)
        print(f"\n报告已写入: {args.out}")

    return 1 if any(i["level"] == ERROR for i in issues) else 0


if __name__ == "__main__":
    raise SystemExit(main())
