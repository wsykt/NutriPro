# -*- coding: utf-8 -*-
"""P2-2 上下文层三块的自检：用户档案 / 健康推导 / 对话历史裁剪。

本文件里有一个**通用断言**（``test_all_context_assemblies_are_trace_writable``）：
它检查每个装配器 ``to_dict()`` 产出的键都在 trace 白名单里。
加它的原因很直接 —— ``ctx_*`` 那一组字段**从写下的那天起就不在白名单里**，
于是 ``add_trace_fields(**assembly.to_dict())`` 一直在静默丢弃
"模型读到了多少上下文"这条信息，而没有任何人发现。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from context import (  # noqa: E402
    ContextAssembly,
    HealthDerivation,
    HistoryAssembly,
    ProfileAssembly,
    bmi_band,
    build_profile_block,
    compute_bmi,
    crowd_of,
    derive_health,
    bmi_band_id,
    mifflin_st_jeor,
    render_health_block,
    trim_history,
)

# 上游两个快照生产者的真实形状（取自 Java 侧代码）
CHAT_SNAPSHOT = {                      # AiChatContextBuilder
    "date": "2026-10-13",
    "profile": {
        "username": "test001", "gender": "女", "age": 28,
        "height_cm": 162, "weight_kg": 58, "bmi": 22.1,
        "crowdType": "孕妇",
    },
}
PIPELINE_SNAPSHOT = {                  # AiPipelineController.profileToAi（扁平）
    "username": "test001", "gender": "女", "age": 28,
    "height": 162, "weight": 58, "crowd_type": "孕妇",
    "taste_preference": "清淡",
}


# ----------------------------------------------------------------------
# 用户档案：跨形状兼容（这里修掉了一个真实 bug）
# ----------------------------------------------------------------------

def test_profile_reads_chat_shape():
    asm = build_profile_block(CHAT_SNAPSHOT["profile"])
    assert asm.used["height_cm"] == 162
    assert asm.used["weight_kg"] == 58
    assert asm.used["crowd_type"] == "孕妇"
    assert "身高：162cm" in asm.text


def test_profile_reads_pipeline_shape():
    """扁平且用 snake_case 的快照也必须能读出来。"""
    asm = build_profile_block(PIPELINE_SNAPSHOT)
    assert asm.used["height_cm"] == 162, "height 没有被归一到 height_cm"
    assert asm.used["weight_kg"] == 58, "weight 没有被归一到 weight_kg"
    assert asm.used["crowd_type"] == "孕妇"


def test_profile_derives_bmi_when_absent():
    """上游不下发 bmi 时自行推算 —— 不依赖对方一定算好。

    AiPipelineController.profileToAi **确实不下发 bmi**，
    而它会算出 bmi 却留在另一个 map 里。
    """
    asm = build_profile_block(PIPELINE_SNAPSHOT)
    assert "bmi" in asm.used
    assert "bmi" in asm.derived
    assert asm.used["bmi"] == pytest.approx(22.1, abs=0.1)


def test_profile_prefers_upstream_bmi_over_derived():
    asm = build_profile_block(CHAT_SNAPSHOT["profile"])
    assert asm.used["bmi"] == 22.1
    assert "bmi" not in asm.derived


def test_profile_reports_missing_expected_fields():
    """缺失要留痕 —— 这样"上游改了字段名"下一次会看得见。"""
    asm = build_profile_block({"username": "x", "gender": "女"})
    assert set(asm.missing) >= {"age", "height_cm", "weight_kg", "crowd_type"}
    assert "age" in asm.to_dict()["ctx_profile_missing"]


def test_profile_reports_unknown_keys():
    """上游加了新字段但这里没登记 → 记进 unknown_keys，而不是悄悄用不上。"""
    asm = build_profile_block({"age": 30, "new_fancy_field": 1,
                               "_internal": 2})
    assert asm.unknown_keys == ["new_fancy_field"], "下划线开头的内部键应忽略"


def test_profile_empty_input_is_safe():
    asm = build_profile_block(None)
    assert asm.is_empty and asm.missing
    assert build_profile_block({}).is_empty


def test_compute_bmi_rejects_bad_input():
    assert compute_bmi(162, 58) == pytest.approx(22.1, abs=0.1)
    assert compute_bmi(0, 58) is None
    assert compute_bmi(None, 58) is None
    assert compute_bmi("abc", 58) is None


# ----------------------------------------------------------------------
# 人群标签：跨形状（这是聊天路径上人群护栏失效的根因）
# ----------------------------------------------------------------------

def test_crowd_of_handles_nested_and_flat():
    assert crowd_of(CHAT_SNAPSHOT) == "孕妇"       # 嵌套 + camelCase
    assert crowd_of(PIPELINE_SNAPSHOT) == "孕妇"   # 扁平 + snake_case


def test_crowd_of_accepts_profile_itself():
    assert crowd_of({"crowdType": "高血压"}) == "高血压"
    assert crowd_of({"crowd_type": "糖尿病"}) == "糖尿病"


def test_crowd_of_defaults_when_absent():
    assert crowd_of({}) == ""
    assert crowd_of(None) == ""
    assert crowd_of({}, default="普通人") == "普通人"
    assert crowd_of({"profile": "not-a-dict"}) == ""


def test_crowd_of_does_not_return_whitespace():
    assert crowd_of({"crowd_type": "  孕妇  "}) == "孕妇"


# ----------------------------------------------------------------------
# 健康推导
# ----------------------------------------------------------------------

def test_mifflin_st_jeor_known_values():
    """手算校验：女 28 岁 162cm 58kg → 10*58 + 6.25*162 - 5*28 - 161"""
    expected = round(10 * 58 + 6.25 * 162 - 5 * 28 - 161, 1)
    assert mifflin_st_jeor("女", 28, 162, 58) == expected
    assert mifflin_st_jeor("男", 28, 178, 80) == round(
        10 * 80 + 6.25 * 178 - 5 * 28 + 5, 1)


def test_mifflin_refuses_to_guess_without_gender():
    """性别未知时不猜 —— 男女公式差 166 kcal，猜错等于建议全错。"""
    assert mifflin_st_jeor("", 28, 162, 58) is None
    assert mifflin_st_jeor(None, 28, 162, 58) is None


def test_mifflin_rejects_incomplete_input():
    assert mifflin_st_jeor("女", None, 162, 58) is None
    assert mifflin_st_jeor("女", 28, 0, 58) is None


def test_bmi_band_thresholds():
    """五档分级，阈值取"<上界"（半开区间），与知识库 BMI_RANGES 一致。"""
    assert bmi_band(17.0) == "过低"
    assert bmi_band(19.0) == "偏低"
    assert bmi_band(22.0) == "正常"
    assert bmi_band(26.0) == "偏高"
    assert bmi_band(30.0) == "超高"
    assert bmi_band(None) is None and bmi_band(0) is None


def test_bmi_band_id_matches_kb_schema():
    """档位 id 必须与知识库元数据硬过滤用的键一致，否则存得进、检索不到。"""
    assert bmi_band_id(17.0) == "very_low"
    assert bmi_band_id(19.0) == "low"
    assert bmi_band_id(22.0) == "normal"
    assert bmi_band_id(26.0) == "high"
    assert bmi_band_id(30.0) == "very_high"


def test_bmi_band_boundary_is_half_open():
    """边界必须落在上一档：24.0 属偏高、28.0 属超高（与入库侧口径一致）。"""
    assert bmi_band(23.9) == "正常"
    assert bmi_band(24.0) == "偏高"
    assert bmi_band(27.9) == "偏高"
    assert bmi_band(28.0) == "超高"


def test_derive_health_marks_upstream_vs_derived():
    """来源要标注：是上游给的还是本地算的，决定出问题时该找谁。"""
    up = derive_health({"gender": "女", "age": 28, "height_cm": 162,
                        "weight_kg": 58, "bmr": 1300})
    assert up.sources["bmr"] == "upstream"

    d = derive_health({"gender": "女", "age": 28, "height_cm": 162,
                       "weight_kg": 58})
    assert d.sources["bmr"] == "derived"
    assert d.values["target_kcal"] > d.values["bmr"] > 0


def test_derive_health_flags_special_crowd():
    """孕妇不适用成人 BMI 分级 —— 必须显式标出来。"""
    d = derive_health({"gender": "女", "age": 28, "height_cm": 162,
                       "weight_kg": 58, "crowd_type": "孕妇", "bmi": 22.1})
    assert d.values["special_crowd"] == "孕妇"
    assert "不适用成人 BMI 分级" in render_health_block(d)


def test_derive_health_reports_missing_instead_of_faking():
    """缺参数 → 记 missing，不产出编造的数字。"""
    d = derive_health({"age": 28})
    assert "bmr" in d.missing
    assert "bmr" not in d.values
    assert render_health_block(d) == "" or "基础代谢" not in render_health_block(d)


def test_render_health_block_empty_when_nothing_derived():
    assert render_health_block(HealthDerivation()) == ""


# ----------------------------------------------------------------------
# 对话历史裁剪
# ----------------------------------------------------------------------

def _history(turns):
    out = []
    for q, a in turns:
        out.append({"role": "user", "content": q})
        out.append({"role": "assistant", "content": a})
    return out


def test_history_keeps_recent_turns():
    msgs = _history([(f"问题{i}", f"回答{i}") for i in range(10)])
    asm = trim_history(msgs, max_turns=3)
    assert asm.kept == 6
    assert asm.messages[0]["content"] == "问题7"
    assert asm.messages[-1]["content"] == "回答9"
    assert asm.dropped_messages == 14


def test_history_never_splits_a_turn():
    """裁剪以**问答为单位**：不留"没有提问的答案"。

    只按条数截断时很容易留下一个 assistant 回答、却把它的提问切掉，
    模型看到一段没有问题的答案只能瞎接。
    """
    msgs = _history([(f"问题{i}", f"回答{i}") for i in range(5)])
    for max_turns in (1, 2, 3):
        asm = trim_history(msgs, max_turns=max_turns)
        roles = [m["role"] for m in asm.messages]
        assert roles[0] == "user", f"max_turns={max_turns} 时首条不是用户提问"
        assert len(roles) % 2 == 0, f"max_turns={max_turns} 时切出了半轮"


def test_history_drops_dangling_assistant_first():
    """开头悬空的 assistant（没有配对提问）优先被丢掉。"""
    msgs = [{"role": "assistant", "content": "悬空回答"}] + \
        _history([("问题1", "回答1"), ("问题2", "回答2")])
    asm = trim_history(msgs, max_turns=2)
    assert "悬空回答" not in [m["content"] for m in asm.messages]


def test_history_respects_char_budget():
    """字符预算是硬约束 —— 条数相同、长度可以差一个数量级。"""
    msgs = _history([("短问题", "很长的回答" * 100),
                     ("问题2", "正常回答")])
    asm = trim_history(msgs, max_turns=10, max_chars=300,
                       max_chars_per_message=1000)
    assert asm.used_chars <= 300 + len("很长的回答" * 100)  # 至少保住最近一轮
    assert asm.dropped_turns >= 1


def test_history_truncates_overlong_single_message():
    """一条超长回答不该吃光整个历史预算。"""
    long_answer = "长" * 5000
    msgs = _history([("问", long_answer)])
    asm = trim_history(msgs, max_chars_per_message=600)
    assert asm.truncated == 1
    assert len(asm.messages[-1]["content"]) <= 601


def test_history_reports_metadata_for_trace():
    msgs = _history([(f"q{i}", f"a{i}") for i in range(5)])
    d = trim_history(msgs, max_turns=2).to_dict()
    assert d["ctx_history_available"] == 10
    assert d["ctx_history_kept"] == 4
    assert d["ctx_history_dropped"] == 6
    assert d["ctx_history_dropped_turns"] == 3


def test_history_handles_empty_and_garbage():
    assert trim_history(None).is_empty
    assert trim_history([]).is_empty
    asm = trim_history([None, "x", {"role": "user", "content": "hi"}])
    assert asm.kept == 1, "非字典条目应被跳过而不是崩溃"


def test_history_normalizes_unknown_role():
    asm = trim_history([{"role": "weird", "content": "x"}])
    assert asm.messages[0]["role"] == "user"


# ----------------------------------------------------------------------
# 通用断言：装配器的留痕字段必须可写
# ----------------------------------------------------------------------

def test_all_context_assemblies_are_trace_writable():
    """**每个装配器 ``to_dict()`` 的键都必须在 trace 白名单里。**

    加这个测试的直接原因：``ctx_*`` 那一组字段从写下的那天起就不在白名单里，
    于是 ``add_trace_fields(**assembly.to_dict())`` 一直**静默丢弃**
    "模型读到了多少上下文"这条信息 —— 不报错、不告警、没人发现。

    这类"字段名对不上就静默丢数据"的坑在本项目已经踩过三次
    （trace 表列名 / flywheel 字段 / ctx_* 字段），所以这里做成通用断言，
    以后新增装配器时自动被覆盖。
    """
    from observability import trace as trace_mod
    assemblies = {
        "ContextAssembly": ContextAssembly(budget_chars=100),
        "ProfileAssembly": ProfileAssembly(),
        "HistoryAssembly": HistoryAssembly(),
        "HealthDerivation": HealthDerivation(),
    }
    bad = {}
    for name, asm in assemblies.items():
        keys = set(asm.to_dict())
        missing_fields = keys - set(trace_mod._FIELDS)
        missing_types = keys - set(trace_mod._COLUMN_TYPES)
        if missing_fields or missing_types:
            bad[name] = {
                "不在白名单（会被静默丢弃）": sorted(missing_fields),
                "无列类型登记（迁移补不上）": sorted(missing_types),
            }
    assert not bad, f"上下文留痕字段未接进 trace：{bad}"


def test_context_assemblies_never_trace_raw_text():
    """装配器的 ``to_dict()`` **不得包含正文** —— 那是隐私设计的一部分。

    只记用量与统计，不记内容。写正文进 trace 会让"问答正文默认不落库"
    这条前置条件从侧门被绕过。
    """
    long_text = "孕期应避免饮酒，这是一段很长的回答内容。" * 20
    asm = build_profile_block({"age": 30, "username": long_text})
    dumped = str(asm.to_dict())
    assert long_text[:20] not in dumped
    assert "content" not in dumped
