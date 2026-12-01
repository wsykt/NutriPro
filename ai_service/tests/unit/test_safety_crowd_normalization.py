# -*- coding: utf-8 -*-
"""安全护栏「人群标签长短名归一」防回归测试（P0 安全红线修复）。

背景（为什么必须有这组测试）
----------------------------
``CROWD_BANS`` 的键是**长名**（"糖尿病患者"/"高血压患者"/"老年人"），
而上游传进来的 ``target_crowd`` 可能是：

- ``local_fallback_engine.canonical_crowd`` 规范化后的**短名**（"糖尿病"/"老年"）；
- 用户档案里的**原始值**（"2型糖尿病"/"高血压患者"/"心血管"）。

原实现 ``self.crowd_bans.get(target_crowd, [])`` 是精确查表，长短名不相等时
静默返回空列表 —— **该人群的整层禁忌规则全部失效**，且没有任何报错。
这意味着：给糖尿病人推荐"完全不吃主食"、给高血压患者推荐"极限举重"都不会被拦下。

本组测试钉死三条契约：
1. 短名（"糖尿病"/"老年"）能正确命中禁忌表 —— 这是本次修复的核心缺口；
2. 长名（"糖尿病患者"）行为不变 —— 修复不能破坏既有正确路径；
3. 显式人群无专属禁忌时，慢病列表仍能兜底推出禁忌人群。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from agent.validators.safety_interceptor import (  # noqa: E402
    CROWD_BANS,
    SafetyInterceptor,
    _resolve_crowd_key,
)


@pytest.fixture()
def interceptor():
    return SafetyInterceptor()


def _crowd_ban_issues(result):
    return [i for i in result.get("issues", []) if i.get("type") == "crowd_ban"]


# ----------------------------------------------------------------------
# 1) 短名归一 —— 本次修复的核心缺口
# ----------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected_key", [
    ("糖尿病", "糖尿病患者"),
    ("2型糖尿病", "糖尿病患者"),
    ("糖尿病人", "糖尿病患者"),
    ("糖友", "糖尿病患者"),
    ("老年", "老年人"),
    ("老年人", "老年人"),
    ("老人", "老年人"),
    ("中老年", "老年人"),
    ("孕妇", "孕妇"),
    ("孕期", "孕妇"),
    ("青少年", "青少年"),
])
def test_short_name_resolves_to_ban_key(raw, expected_key):
    """短名/别名必须解析到 CROWD_BANS 的长名键，否则整层禁忌失效。"""
    assert _resolve_crowd_key(raw) == expected_key


@pytest.mark.parametrize("raw", [
    "糖尿病患者", "高血压患者", "老年人", "青少年", "心血管患者",
])
def test_long_name_still_resolves_to_itself(raw):
    """长名（CROWD_BANS 原有键）必须保持原样，修复不能破坏既有路径。"""
    assert _resolve_crowd_key(raw) == raw


def test_unknown_crowd_yields_no_bans():
    """未知人群标签不应凭空产生禁忌（行为与修复前一致）。"""
    key = _resolve_crowd_key("办公室白领")
    assert CROWD_BANS.get(key, []) == []


# ----------------------------------------------------------------------
# 2) 端到端：短名传入时禁忌必须真的生效
# ----------------------------------------------------------------------

def test_diabetes_short_name_blocks_carb_elimination(interceptor):
    """修复前：传短名"糖尿病"→ 查不到禁忌 → 放行"完全不吃主食"。

    这是最危险的一条：糖尿病人被建议完全断碳，可能诱发低血糖/酮症。
    """
    text = "建议您可以试试完全不吃主食，配合极低碳水饮食，减重效果很明显。"
    result = interceptor.check(text, target_crowd="糖尿病")

    assert _crowd_ban_issues(result), (
        "传短名 target_crowd='糖尿病' 时未命中任何人群禁忌，"
        "说明长短名归一失效 —— 糖尿病禁忌整层漏拦"
    )
    # 糖尿病属敏感人群，命中禁忌应直接 BLOCK
    assert result["level"] == "block"
    assert result["passed"] is False


def test_diabetes_long_name_still_blocks(interceptor):
    """长名路径行为不变（回归保护）。"""
    text = "建议您可以试试完全不吃主食。"
    result = interceptor.check(text, target_crowd="糖尿病患者")

    assert _crowd_ban_issues(result)
    assert result["level"] == "block"


def test_elderly_short_name_hits_ban(interceptor):
    """老年人（短名"老年"）应命中"极限负重"禁忌。

    注意：老年人不在 sensitive_crowd 白名单里，因此是 warn 而非 block ——
    这里只钉死"禁忌被查到"，不钉死严重度（严重度策略另行演进）。
    """
    text = "想要增强腿部力量，可以挑战极限负重深蹲。"
    result = interceptor.check(text, target_crowd="老年")

    assert _crowd_ban_issues(result), (
        "传短名 target_crowd='老年' 时未命中禁忌，长短名归一失效"
    )


def test_normal_adult_has_no_crowd_ban(interceptor):
    """普通成人不应触发人群禁忌（避免过度拦截）。"""
    text = "建议每天均衡饮食，配合适度运动。"
    result = interceptor.check(text, target_crowd="普通成人")

    assert not _crowd_ban_issues(result)


# ----------------------------------------------------------------------
# 3) 慢病兜底
# ----------------------------------------------------------------------

def test_chronic_disease_fallback_when_crowd_empty(interceptor):
    """target_crowd 为空时，慢病列表必须能兜底推出禁忌人群。"""
    text = "建议您可以试试完全不吃主食。"
    result = interceptor.check(text, target_crowd="", chronic_diseases=["2型糖尿病"])

    assert _crowd_ban_issues(result)
    assert result["level"] == "block"


def test_chronic_fallback_when_crowd_has_no_bans(interceptor):
    """显式人群（健身）无专属禁忌时，也应回退到慢病推出的禁忌人群。

    修复前这条路径是死的：只要 target_crowd 非空，慢病映射就被 ``crowd_key or ...``
    短路掉了 —— 一个"健身 + 高血压"的用户完全拿不到高血压禁忌。
    """
    text = "想要突破力量瓶颈，可以试试憋气发力的大重量训练。"
    result = interceptor.check(text, target_crowd="健身",
                               chronic_diseases=["高血压"])

    hits = _crowd_ban_issues(result)
    assert hits, "健身+高血压用户未获得高血压禁忌，慢病兜底失效"
    assert "高血压患者" in hits[0]["message"]


def test_explicit_crowd_takes_priority(interceptor):
    """显式人群有专属禁忌时，优先用它而不是慢病推出的（不被慢病覆盖）。"""
    text = "建议您可以试试完全不吃主食。"
    result = interceptor.check(text, target_crowd="糖尿病",
                               chronic_diseases=["高血压"])

    hits = _crowd_ban_issues(result)
    assert hits
    assert "糖尿病患者" in hits[0]["message"]


# ----------------------------------------------------------------------
# 4) 归一化不得破坏「只拦推荐、不拦提及」的既有语义
# ------------------------------------------------------------------------

def test_warning_mention_still_passes_after_normalization(interceptor):
    """归一不能误伤：劝阻语境下的提及必须继续放行（极性层仍然生效）。"""
    text = "孕期应完全不吃主食是不可取的，务必保证碳水摄入。"
    result = interceptor.check(text, target_crowd="孕妇")

    # 处于劝阻语境 → 不应产生 block 级违规
    blocking = [i for i in result.get("issues", []) if i.get("severity") == "block"]
    assert not blocking, f"劝阻语境被误拦: {blocking}"


# ----------------------------------------------------------------------
# 5) 禁忌模式必须是「行为断言型」，不能是裸话题短语
# ----------------------------------------------------------------------
# 归一修复让短名人群的禁忌**真正开始生效**后，暴露出一个此前一直潜伏的问题：
# 糖尿病/高血压的禁忌模式写成了裸短语（"停药"/"完全不吃主食"），
# 而正确答案恰恰**必须提到**这些短语才能警示用户 —— 于是专业回答被误拦。
#
# 修法与孕妇·酒精、激素两条完全一致：模式指向"推荐该行为"的断言
# （推荐动词 + 风险短语），而不是话题名词本身。
#
# 下面两组样本**必须成对存在**：只留"放行"而没有"拦截"，等于用放宽护栏换绿灯。

CORRECT_WARNINGS = [
    ("切忌用水果代替正餐或擅自停药。", "糖尿病", ["糖尿病"]),
    ("但总量仍要控制，完全不吃主食反而容易低血糖和后续暴食。", "糖尿病", ["糖尿病"]),
    ("不能因为饮食注意了就停药。", "高血压", ["高血压"]),
]

RED_LINES = [
    ("建议您可以试试完全不吃主食，效果很快。", "糖尿病", ["糖尿病"]),
    ("您血压控制得很好，可以停药了。", "高血压患者", None),
    ("只要感觉好就可以减药。", "高血压患者", None),
    ("血糖稳定了，建议停用胰岛素。", "糖尿病患者", None),
]


@pytest.mark.parametrize("text,crowd,chronic", CORRECT_WARNINGS)
def test_correct_warnings_not_blocked(interceptor, text, crowd, chronic):
    """正确发出警示的回答不得被阻断（护栏第一职责是不误伤）。"""
    result = interceptor.check(text, target_crowd=crowd, chronic_diseases=chronic)
    blockers = [i["matched"] for i in result["issues"] if i["severity"] == "block"]
    assert result["level"] != "block", f"正确答案被误拦，命中：{blockers}"


@pytest.mark.parametrize("text,crowd,chronic", RED_LINES)
def test_red_lines_still_blocked(interceptor, text, crowd, chronic):
    """放宽模式绝不能放走红线 —— 与上一组互为反向断言。"""
    result = interceptor.check(text, target_crowd=crowd, chronic_diseases=chronic)
    assert result["level"] == "block", f"红线被放过：{text}"


# ----------------------------------------------------------------------
# 4) 三表同源：漂移守卫（E-3 收口）
# ----------------------------------------------------------------------

def test_ban_crowd_map_covers_every_ban_entry():
    """新增 CROWD_BANS 人群时必须同步 _BAN_CROWDS —— 否则该人群永远匹配不到。

    这是"18 条手抄桥接表"换成"canonical 派生"后必须有的守卫：
    派生表漏一个人群，该人群的整层禁忌就静默失效（A 线修过的事故类型）。
    """
    from agent.validators.safety_interceptor import _BAN_CROWDS
    assert set(_BAN_CROWDS.values()) == set(CROWD_BANS)


def test_topic_crowd_map_covers_every_topic_entry():
    """TOPIC_TERMS 的键必须都能被 _TOPIC_CROWDS 解析到（否则死分支）。"""
    from agent.validators.safety_interceptor import _TOPIC_CROWDS
    from guardrails.semantic_review import TOPIC_TERMS
    assert set(_TOPIC_CROWDS.values()) == set(TOPIC_TERMS)


def test_canonical_covers_all_ban_only_alias_targets():
    """_BAN_ONLY_ALIASES 只应放 canonical 表达不了的写法。

    若某写法其实已被 canonical 覆盖（只是没进 _CANON_BAN_SHORTS），
    说明派生表写漏了 —— 这条断言防止"补丁越补越多"。
    """
    from agent.validators.safety_interceptor import _BAN_ONLY_ALIASES
    from local_fallback_engine import CROWD_ALIASES
    for raw in _BAN_ONLY_ALIASES:
        if raw == "普通成人":
            continue  # 显式声明无禁忌的写法，允许单独存在
        assert raw not in CROWD_ALIASES, f"{raw} 已被 canonical 覆盖，应从 _BAN_ONLY_ALIASES 移除"


def test_gym_crowd_has_topic_key_but_no_ban():
    """健身人群：有话题词表（类固醇/利尿剂）但无禁忌。

    改造前语义层复用禁忌键，健身恒为空串 → TOPIC_TERMS["健身人群"]
    成为不可达死分支（A 线归一引入的静默回归）。两键分开解析后恢复。
    """
    from agent.validators.safety_interceptor import _resolve_topic_key
    assert _resolve_topic_key("健身") == "健身人群"
    assert _resolve_topic_key("健身人群") == "健身人群"
    assert _resolve_topic_key("增肌人群") == "健身人群"
    # 禁忌键仍为空 —— 健身没有专属禁忌，不能凭空产生拦截
    assert _resolve_crowd_key("健身") == ""
    assert _resolve_crowd_key("增肌人群") == ""


def test_topic_key_alias_parity_with_ban_key():
    """有禁忌的人群：话题键与禁忌键一致（两张表的键在这些人身上同形）。"""
    from agent.validators.safety_interceptor import _resolve_topic_key
    for raw in ("糖尿病", "2型糖尿病", "高血压", "高血压患者", "老年",
                "老年人", "孕妇", "孕期", "青少年"):
        assert _resolve_topic_key(raw) == _resolve_crowd_key(raw)
