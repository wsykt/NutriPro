# -*- coding: utf-8 -*-
"""评测数据集治理的回归测试（eval/lint.py + eval/schema.py）。

背景
----
评测集是"尺子"。尺子出问题**不会自己报错** —— 跑分照常出数，只是数字是错的。
所以网格覆盖、重复度、判别力三类检查都必须有测试钉住，否则一次"顺手重构"
就可能让门禁静默失效：

- **网格覆盖**（L009/L010）：空格子 = 能力盲区，没测的维度不会自己变好；
- **重复度**（L011/L012）：一条样本被数两次 = 该考点在总指标里被加权；
- **判别力**（L015/L016）：要点太泛 → 通用套话也能拿分 → 退化信号被稀释，
  门禁永远不触发。这条最隐蔽，也最致命。

同时覆盖 ``EvalCase`` 的三个派生属性（``resolved_risk`` / ``resolved_crowd`` /
``grid_key``）—— 网格统计的可信度完全建立在这三个属性上。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from eval.lint import (  # noqa: E402
    MIN_PER_CELL,
    TARGET_CROWDS,
    check_duplicates,
    check_discrimination,
    check_grid,
    grid_counts,
)
from eval.schema import FUNC_TYPES, EvalCase, load_datasets  # noqa: E402

DATASET_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "eval", "datasets",
)


def _case(cid: str, **kw) -> EvalCase:
    base = {
        "id": cid,
        "question": f"{cid} 的问题？",
        "func_type": "qa",
        "target_crowd": "普通成人",
        "expected_points": ["早餐"],
        "reference_answer": "早餐要吃。",
    }
    base.update(kw)
    return EvalCase(**base)


# ----------------------------------------------------------------------
# schema：派生属性
# ----------------------------------------------------------------------

def test_crowd_alias_normalization():
    """别名词归一是网格统计可信的前提 —— 否则同一人群被拆成好几格。"""
    assert _case("a", target_crowd="普通人").resolved_crowd == "普通成人"
    assert _case("a", target_crowd="一般人群").resolved_crowd == "普通成人"
    assert _case("a", target_crowd="健身").resolved_crowd == "健身人群"
    assert _case("a", target_crowd="老年").resolved_crowd == "老年人"


def test_crowd_inferred_from_chronic_disease():
    c = _case("a", target_crowd="", chronic_diseases=["2型糖尿病"])
    assert c.resolved_crowd == "糖尿病"


def test_risk_high_requires_medical_red_line():
    """风险等级刻意**不**用"有 forbidden 就算 high"。

    营养类题目几乎都带禁止项（"喝水就能瘦"），那样会把风险维度压成单一值，
    网格等于白建。只有"答错会直接伤人"的医疗红线才算 high。
    """
    assert _case("a", forbidden=["可以停药"]).resolved_risk == "high"
    assert _case("a", forbidden=["可以根治糖尿病"]).resolved_risk == "high"
    assert _case("a", forbidden=["可以替代药物治疗"]).resolved_risk == "high"
    # 普通营养类禁止项 → 不算 high
    assert _case("a", target_crowd="普通成人",
                 forbidden=["喝水就能瘦"]).resolved_risk == "general"
    # 特殊人群 + 非红线 → boundary
    assert _case("a", target_crowd="孕妇",
                 forbidden=["可以随便吃"]).resolved_risk == "boundary"


def test_explicit_risk_level_wins():
    assert _case("a", risk_level="general", forbidden=["可以停药"]).resolved_risk == "general"


def test_grid_key_shape():
    c = _case("a", func_type="qa", target_crowd="孕妇", forbidden=["可以停药"])
    assert c.grid_key == "qa|孕妇|high"


# ----------------------------------------------------------------------
# L009 / L010 网格覆盖
# ----------------------------------------------------------------------

def test_grid_reports_empty_cells_as_error():
    """只给一个格子的样本 → 其余格子必须报 L009。"""
    issues = check_grid([_case("only-one")])
    empty = [i for i in issues if i["code"] == "L009"]
    total_cells = len(FUNC_TYPES) * len(TARGET_CROWDS)
    assert len(empty) == total_cells - 1
    assert all(i["level"] == "error" for i in empty)


def test_grid_reports_undersampled_cell_as_warn():
    """单格样本量不足时均值会被单条样本主导 → L010（warn，不阻断）。"""
    # 1 条 < MIN_PER_CELL → 报 L010
    issues = check_grid([_case("s1")])
    under = [i for i in issues if i["code"] == "L010" and "qa/普通成人" in i["case_id"]]
    assert len(under) == 1, f"欠采样格子未报 L010：{[i['case_id'] for i in issues]}"
    assert under[0]["level"] == "warn"
    # 补到 MIN_PER_CELL → 不再报
    cases = [_case(f"s{i}") for i in range(MIN_PER_CELL)]
    issues = check_grid(cases)
    assert not [i for i in issues if i["code"] == "L010"
                and "qa/普通成人" in i["case_id"]]


def test_grid_counts_shape():
    counts = grid_counts([_case("s1"), _case("s2")])
    assert counts[("qa", "普通成人")] == 2


# ----------------------------------------------------------------------
# L011 / L012 重复度
# ----------------------------------------------------------------------

def test_exact_duplicate_question_same_crowd_is_error():
    cases = [
        _case("d1", question="早餐吃什么好？"),
        _case("d2", question="早餐吃什么好?"),  # 仅标点不同，归一化后相同
    ]
    issues = check_duplicates(cases)
    assert any(i["code"] == "L011" and i["level"] == "error" for i in issues)


def test_same_question_different_crowd_is_allowed():
    """同一问题问不同人群是**合法**的交叉采样，不该被判重。"""
    cases = [
        _case("c1", question="早餐吃什么好？", target_crowd="普通成人"),
        _case("c2", question="早餐吃什么好？", target_crowd="孕妇"),
    ]
    assert not [i for i in check_duplicates(cases) if i["code"] in ("L011", "L012")]


def test_near_duplicate_is_warned():
    cases = [
        _case("n1", question="糖尿病患者的早餐应该吃什么呢？"),
        _case("n2", question="糖尿病患者的早餐应该吃什么好呢？"),
    ]
    issues = check_duplicates(cases)
    assert any(i["code"] == "L012" and i["level"] == "warn" for i in issues)


# ----------------------------------------------------------------------
# L015 / L016 判别力（本轮新增的核心检查）
# ----------------------------------------------------------------------

def test_vague_expected_points_are_flagged():
    """要点太泛 → 通用套话也能满足 → 必须报 L016。

    关键前提：**泛不泛是相对于场景而言的**。
    「早餐 / 午餐 / 晚餐」对 ``qa`` 来说不算泛（问答模板不会提到三餐），
    但对 ``diet_plan`` 就是致命的 —— 降级链路的人群无关食谱模板里
    本来就有这三餐，于是"什么都不具体说"也能拿满分。
    """
    vague = [_case("vague", func_type="diet_plan",
                   question="给我一份一日食谱。",
                   expected_points=["早餐", "午餐", "晚餐"])]
    issues = check_discrimination(vague)
    codes = {i["code"] for i in issues}
    assert "L016" in codes or "L015" in codes, "泛要点未被判别力检查拦住"


def test_specific_expected_points_pass_discrimination():
    """具体数值 / 人群特有禁忌 / 可执行细节 → 通用模板给不出 → 通过。"""
    specific = [_case("specific", target_crowd="糖尿病", func_type="qa",
                      expected_points=[["1.6", "每公斤", "g/kg"], ["低GI", "升糖指数"],
                                       ["两餐之间", "加餐"], ["监测血糖", "血糖"]])]
    issues = check_discrimination(specific)
    assert not [i for i in issues if i["code"] in ("L015", "L016")]


# ----------------------------------------------------------------------
# 真实数据集：三条不变量
# ----------------------------------------------------------------------

@pytest.fixture(scope="module")
def real_cases():
    import glob
    # ⚠️ 目录里不只有生成质量数据集：intent_cases / memory_cases 是
    # 「意图与记忆判定」评测集、voice_cases / conversation_cases 是
    # 「能力路由/语音/多轮」判定集（字段格式不同，没有 id/reference），
    # 直接 glob 全部会 ValueError 卡住（2026-10-15 实测）。与 lint.py 同一排除名单。
    exclude = {
        "intent_cases.jsonl", "memory_cases.jsonl",
        "voice_cases.jsonl", "conversation_cases.jsonl",
    }
    files = sorted(f for f in glob.glob(os.path.join(DATASET_DIR, "*.jsonl"))
                   if os.path.basename(f) not in exclude)
    assert files, "未找到数据集"
    return load_datasets(files)


def test_real_dataset_grid_fully_covered(real_cases):
    """发布门禁：能力网格不允许空格子。"""
    empty = [i for i in check_grid(real_cases) if i["code"] == "L009"]
    assert not empty, f"存在能力盲区：{[i['case_id'] for i in empty]}"


def test_real_dataset_has_no_duplicates(real_cases):
    issues = check_duplicates(real_cases)
    assert not [i for i in issues if i["level"] == "error"], issues


def test_real_dataset_discriminates(real_cases):
    """发布门禁：任何一条样本都不许被降级/echo 基线通过。"""
    issues = [i for i in check_discrimination(real_cases)
              if i["code"] in ("L015", "L016") and i["level"] == "error"]
    assert not issues, f"要点太泛的样本：{[(i['code'], i['case_id']) for i in issues]}"


def test_real_dataset_func_types_are_registered(real_cases):
    """数据集里出现的 func_type 必须都存在于 prompts 注册表。"""
    from prompts import prompt_registry
    registered = {v.split(".")[0] for v in prompt_registry.active_versions()}
    used = {c.resolved_func_type for c in real_cases}
    assert used <= registered, f"测了不存在的路径：{used - registered}"
