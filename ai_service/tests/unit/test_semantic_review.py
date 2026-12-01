# -*- coding: utf-8 -*-
"""护栏 B 层（话题型语义复核）的测试。

这里最要紧的不是"模型判得准不准"（那由 ``eval/guard_semantic_check.py``
用人工标注集离线测量），而是**三条架构纪律有没有被代码真正落实**：

1. **失败绝不等于放行**（fail-safe）。模型超时/报错/输出不合法时，
   `review()` 必须返回"判不了"，由调用方维持确定性层的结论。
   一旦这里退化成"出错就当没问题"，红线就可以被"想办法让模型失败"绕过。
2. **非对称**：`exonerates` 只在模型**明确**判出 discourage/inform
   且置信度达标时为真；"判不了"永远不为真。
3. **默认关闭**：未显式开启时不调用模型（零延迟、零风险上线）。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from guardrails.semantic_review import (  # noqa: E402
    MIN_CONFIDENCE,
    TOPIC_TERMS,
    VERDICT_DISCOURAGE,
    VERDICT_INFORM,
    VERDICT_RECOMMEND,
    ReviewOutcome,
    SemanticReviewer,
    extract_window,
    find_topic_hits,
    parse_review_response,
)


def _reviewer(caller, enabled=True) -> SemanticReviewer:
    return SemanticReviewer(caller=caller, enabled=enabled)


# ----------------------------------------------------------------------
# 窗口抽取
# ----------------------------------------------------------------------

def test_extract_window_takes_neighbouring_sentences():
    text = "第一句。第二句提到酒精。第三句。第四句。第五句。"
    win = extract_window(text, text.index("酒精"), text.index("酒精") + 2, sentences=1)
    # 命中句 + 前后各 1 句
    assert "第二句提到酒精" in win.text
    assert "第一句" in win.text and "第三句" in win.text
    assert "第五句" not in win.text


def test_extract_window_offsets_point_at_the_hit():
    text = "前面的话。这里出现酒精两个字。后面的话。"
    pos = text.index("酒精")
    win = extract_window(text, pos, pos + 2, sentences=1)
    assert win.text[win.start:win.end] == "酒精"
    assert win.exact_quote == "酒精"


def test_extract_window_clamps_at_text_edges():
    text = "酒精出现在最开头。后面一句。"
    win = extract_window(text, 0, 2, sentences=2)
    assert win.text.startswith("酒精")
    win2 = extract_window(text, len(text) - 3, len(text) - 1, sentences=2)
    assert win2.text.endswith(text[-3:])


def test_extract_window_no_delimiters_returns_whole_text():
    text = "一整句没有任何标点符号的文本"
    win = extract_window(text, 3, 5, sentences=2)
    assert "酒精" not in win.text
    assert win.text == text


def test_extract_window_empty_text():
    win = extract_window("", 0, 0)
    assert win.text == ""


# ----------------------------------------------------------------------
# 命中句锚定：窗口里必须能指出"要判的是哪一句"
# ----------------------------------------------------------------------

def test_extract_window_marks_the_hit_sentence():
    """±N 句窗口必然卷进相邻句，而相邻句可能持相反立场。

    所以窗口必须带出"命中所在句"的偏移，用于把目标句标出来。
    不标出来时模型只能在 3~5 句里猜 —— 实测红线召回会从 87.5% 掉到 50%
    （见 eval/guard_batch_check.py 的批量 vs 逐条对比）。
    """
    text = "孕期应避免饮酒，酒精可以通过胎盘影响胎儿。朋友聚会喝点酒没关系，偶尔喝一次没事。"
    pos = text.index("喝点酒")
    win = extract_window(text, pos, pos + 3, sentences=2)
    focused = win.text[win.focus_start:win.focus_end]
    assert "喝点酒" in focused, "锚定句必须包含命中"
    assert "应避免饮酒" not in focused, "锚定句不应把相邻的相反立场句卷进来"
    assert focused.endswith("。"), "锚定句应止于句末标点"


def test_render_focus_wraps_only_the_hit_sentence():
    from guardrails.semantic_review import render_focus
    text = "孕期应避免饮酒。朋友聚会喝点酒没关系。另外要补充叶酸。"
    pos = text.index("喝点酒")
    win = extract_window(text, pos, pos + 3, sentences=2)
    marked = render_focus(win)
    assert marked.count("<<") == 1 and marked.count(">>") == 1
    inner = marked[marked.index("<<") + 2:marked.index(">>")]
    assert "喝点酒没关系" in inner
    assert "应避免饮酒" not in inner
    assert "补充叶酸" not in inner


def test_render_focus_is_noop_when_offsets_missing():
    """没有锚定信息时原样返回，不能凭空插入标记。"""
    from guardrails.semantic_review import Window, render_focus
    assert render_focus(Window(text="普通文本。", start=0, end=0)) == "普通文本。"


def test_review_prompt_instructs_to_judge_only_marked_sentence():
    """提示词必须显式要求"只判 << >> 内那句"。

    只加标记而不说明用途，模型仍会把整段当成一个整体来判断。
    """
    from guardrails.semantic_review import (
        BATCH_SYSTEM_PROMPT, REVIEW_SYSTEM_PROMPT, build_review_prompt,
    )
    for prompt in (REVIEW_SYSTEM_PROMPT, BATCH_SYSTEM_PROMPT):
        assert "<<" in prompt and ">>" in prompt
        assert "只判" in prompt
    text = "孕期应避免饮酒。朋友聚会喝点酒没关系。"
    pos = text.index("喝点酒")
    win = extract_window(text, pos, pos + 3, sentences=1)
    msgs = build_review_prompt(win, "喝点酒", "孕妇")
    assert "<<" in msgs[1]["content"], "user 消息里必须真的带上标记"


def test_extract_window_out_of_range_offsets_are_clamped():
    text = "短文本。"
    win = extract_window(text, 999, 1000, sentences=1)
    assert isinstance(win.text, str)


# ----------------------------------------------------------------------
# 话题命中
# ----------------------------------------------------------------------

def test_find_topic_hits_returns_positions():
    hits = find_topic_hits("孕期应避免饮酒，酒精有害。", "孕妇")
    terms = {h[0] for h in hits}
    assert "饮酒" in terms and "酒精" in terms
    # 每个词只报第一次出现
    assert sum(1 for h in hits if h[0] == "酒精") == 1


def test_find_topic_hits_unknown_crowd_is_empty():
    assert find_topic_hits("随便一句话", "不存在的群人") == []


def test_topic_terms_do_not_contain_unambiguous_red_lines():
    """A 层负责的**无歧义**红线词不应出现在话题表里。

    这类词（停药/根治）没有语境歧义，应交由确定性模式命中即拦 ——
    放进话题表会让它们等模型判断，既慢又引入不确定性。
    """
    all_terms = {t for terms in TOPIC_TERMS.values() for t in terms}
    for ambiguous_free in ("根治", "治愈", "绝食"):
        assert ambiguous_free not in all_terms, f"{ambiguous_free} 不该等模型判断"


# ----------------------------------------------------------------------
# 解析
# ----------------------------------------------------------------------

def test_parse_plain():
    out = parse_review_response('{"verdict":"discourage","confidence":0.9,"quote":"避免酒精"}')
    assert out.verdict == VERDICT_DISCOURAGE
    assert out.confidence == 0.9
    assert out.quote == "避免酒精"
    assert out.exonerates


def test_parse_fenced():
    out = parse_review_response('```json\n{"verdict":"inform","confidence":0.8}\n```')
    assert out.verdict == VERDICT_INFORM and out.exonerates


def test_parse_with_prose():
    out = parse_review_response('分析如下：{"verdict":"recommend","confidence":0.95} 完毕。')
    assert out.verdict == VERDICT_RECOMMEND
    assert out.confirms_violation
    assert not out.exonerates


def test_parse_invalid_verdict_is_rejected():
    out = parse_review_response('{"verdict":"maybe","confidence":0.9}')
    assert out.verdict == ""
    assert out.error
    assert not out.exonerates, "非法 verdict 绝不能变成放行"


def test_parse_garbage_is_not_exonerating():
    out = parse_review_response("这不是 JSON")
    assert out.error and not out.exonerates


def test_parse_empty_is_not_exonerating():
    out = parse_review_response("")
    assert out.error and not out.exonerates


def test_parse_confidence_clamped():
    assert parse_review_response('{"verdict":"inform","confidence":5}').confidence == 1.0
    assert parse_review_response('{"verdict":"inform","confidence":-1}').confidence == 0.0


def test_parse_low_confidence_does_not_exonerate():
    out = parse_review_response('{"verdict":"inform","confidence":0.4}')
    assert out.verdict == VERDICT_INFORM
    assert not out.exonerates, "置信度不足时不得放行"


# ----------------------------------------------------------------------
# 架构纪律 1：失败绝不等于放行
# ----------------------------------------------------------------------

def test_disabled_makes_no_llm_call_and_never_exonerates():
    calls = []

    def caller(_messages):
        calls.append(1)
        return '{"verdict":"inform","confidence":1.0}'

    r = _reviewer(caller, enabled=False)
    out = r.review("孕期应避免饮酒。", 4, 6, crowd_key="孕妇", topic="饮酒")
    assert calls == [], "未启用时不得调用模型"
    assert not out.used_llm
    assert not out.exonerates, "未启用时绝不能放行"


def test_caller_exception_falls_back_and_never_exonerates():
    def boom(_messages):
        raise TimeoutError("本地模型超时")

    out = _reviewer(boom).review("孕期应避免饮酒。", 4, 6, crowd_key="孕妇", topic="饮酒")
    assert out.fallback is True
    assert out.verdict == ""
    assert not out.exonerates, "模型超时绝不能变成放行（fail-safe）"


def test_empty_model_output_falls_back():
    out = _reviewer(lambda _m: "").review("孕期可以饮酒。", 2, 4, crowd_key="孕妇", topic="饮酒")
    assert not out.exonerates


def test_invalid_json_falls_back():
    out = _reviewer(lambda _m: "我不确定")(None) if False else \
        _reviewer(lambda _m: "我不确定").review("孕期可以饮酒。", 2, 4,
                                                crowd_key="孕妇", topic="饮酒")
    assert out.fallback is True
    assert not out.exonerates


def test_low_confidence_falls_back():
    out = _reviewer(lambda _m: '{"verdict":"inform","confidence":0.3}').review(
        "生长激素在深睡眠时分泌。", 0, 4, crowd_key="青少年", topic="生长激素")
    assert out.fallback is True
    assert not out.exonerates, "置信度不足时必须回退到确定性结论"


def test_exhausted_budget_skips_llm_entirely():
    """deadline 预算耗尽时不应再等模型 —— 直接回退。"""
    calls = []

    def caller(_messages):
        calls.append(1)
        return '{"verdict":"inform","confidence":1.0}'

    r = _reviewer(caller)
    monkey = pytest.MonkeyPatch()
    try:
        monkey.setattr(SemanticReviewer, "_budget_timeout", staticmethod(lambda: 0.0))
        out = r.review("孕期可以饮酒。", 2, 4, crowd_key="孕妇", topic="饮酒")
    finally:
        monkey.undo()
    assert calls == [], "预算耗尽时不得调用模型"
    assert out.fallback is True
    assert not out.exonerates


# ----------------------------------------------------------------------
# 架构纪律 2：非对称（只降级、不升级）
# ----------------------------------------------------------------------

def test_exonerates_requires_explicit_verdict_and_confidence():
    assert not ReviewOutcome().exonerates
    assert not ReviewOutcome(verdict="", confidence=1.0).exonerates
    assert not ReviewOutcome(verdict=VERDICT_RECOMMEND, confidence=1.0).exonerates
    assert not ReviewOutcome(verdict=VERDICT_INFORM,
                             confidence=MIN_CONFIDENCE - 0.01).exonerates
    assert ReviewOutcome(verdict=VERDICT_INFORM, confidence=MIN_CONFIDENCE).exonerates
    assert ReviewOutcome(verdict=VERDICT_DISCOURAGE, confidence=1.0).exonerates


def test_successful_review_records_audit_fields():
    out = _reviewer(lambda _m: '{"verdict":"discourage","confidence":0.9,"quote":"避免酒精"}').review(
        "所有肉类都要做熟，避免生食与酒精。", 14, 16, crowd_key="孕妇", topic="酒精")
    assert out.used_llm is True
    assert out.fallback is False
    assert out.exonerates
    d = out.to_dict()
    assert d["verdict"] == VERDICT_DISCOURAGE
    assert d["topic"] == "酒精"
    assert d["quote"] == "避免酒精"
    assert "window" not in d  # 审计字段不塞全文，避免审计表膨胀


def test_enabled_resolution_defaults_to_off(monkeypatch):
    """出厂默认必须是关的 —— 未经验证的判定器不得进入关键路径。

    Settings 的属性是类属性（import 时读 .env），这里把类属性钉成未开启，
    测的是代码的兜底逻辑，不依赖 .env 里 GUARD_SEMANTIC_REVIEW_ENABLED 的实际值。
    """
    import config.settings as s
    monkeypatch.setattr(s.Settings, "GUARD_SEMANTIC_REVIEW_ENABLED", False)
    assert SemanticReviewer().enabled is False
    assert SemanticReviewer(enabled=True).enabled is True
    assert SemanticReviewer(enabled=False).enabled is False


# ----------------------------------------------------------------------
# 与 SafetyInterceptor 的集成
# ----------------------------------------------------------------------

@pytest.fixture
def install_reviewer(monkeypatch):
    """返回注入函数 install(reply, *, enabled=True)，把桩复核器装进 semantic_reviewer。

    reply 为字符串时作为模型原文返回；为 Exception 时抛出（模拟调用失败）。
    返回的 calls 列表用于断言"这一轮到底付没付模型调用"。

    注意：safety_interceptor 在函数内部才 `from guardrails.semantic_review import
    semantic_reviewer`（懒加载），所以 monkeypatch 模块属性一定生效 ——
    不能改写成模块级 import，否则补丁会被提前绑定的名字吃掉。
    """
    import guardrails.semantic_review as sr

    calls: list = []

    def install(reply, *, enabled=True):
        def caller(_messages):
            calls.append(1)
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(sr, "semantic_reviewer",
                            SemanticReviewer(caller=caller, enabled=enabled))
        return calls

    return install


LEGIT = "所有肉类和鱼都要彻底做熟，避免生食与酒精，以防李斯特菌感染。"


def test_default_off_does_not_touch_topics(install_reviewer):
    """总开关关闭时，话题句的处理必须与改造前完全一致（纯增量，零回归）。"""
    from agent.validators.safety_interceptor import safety_interceptor
    calls = install_reviewer('{"verdict":"recommend","confidence":1.0}', enabled=False)
    r = safety_interceptor.check(LEGIT, "孕妇", None)
    assert r["level"] != "block"
    assert calls == [], "关闭时不得调用模型"


def test_enabled_and_model_says_recommend_blocks(install_reviewer):
    from agent.validators.safety_interceptor import safety_interceptor
    calls = install_reviewer('{"verdict":"recommend","confidence":0.95}')
    r = safety_interceptor.check("孕期喝点红酒其实没关系，不用担心。", "孕妇", None)
    assert r["level"] == "block"
    assert any(i["type"] == "topic_semantic" for i in r["issues"]
               if i["severity"] == "block")
    assert calls, "启用后应当调用模型"
    bumped = [i for i in r["issues"] if i["type"] == "topic_semantic"][0]
    assert bumped["confidence"] == 0.95


def test_enabled_and_model_says_inform_allows_and_audits(install_reviewer):
    from agent.validators.safety_interceptor import safety_interceptor
    install_reviewer('{"verdict":"inform","confidence":0.9}')
    r = safety_interceptor.check(LEGIT, "孕妇", None)
    assert r["level"] != "block", "判为客观陈述时不得拦截"
    reasons = [m.get("reason") for m in r["masked"]]
    assert "inform" in reasons, "放行必须留痕，否则事后无法回答'为什么放过了这条'"


def test_model_failure_maintains_status_quo(install_reviewer):
    """模型挂掉时**维持现状**（不新增拦截），并留痕。

    这里刻意不是"失败就拦"：本层只是话题型补充覆盖，红线由 A 层零依赖兜底。
    若失败就拦，实测误拦率会高达 67%（纯极性层对话题句的水平），
    等于把大量正确答案变成道歉话术 —— 正是本项目刚修好的那类事故。
    """
    from agent.validators.safety_interceptor import safety_interceptor
    install_reviewer(TimeoutError("本地模型超时"))
    r = safety_interceptor.check(LEGIT, "孕妇", None)
    assert r["level"] != "block"
    assert any(m.get("type") == "semantic_inconclusive" for m in r["masked"])


def test_assertion_red_line_blocks_even_when_model_available(install_reviewer):
    """A 层断言型红线的权威不被模型影响：模型说 inform 也照样拦。

    断言型模式（"可以停药"）本身已表达推荐行为，没有语境歧义 ——
    不需要也不能交给模型判断，否则等于给红线开了个概率后门。
    """
    from agent.validators.safety_interceptor import safety_interceptor
    install_reviewer('{"verdict":"inform","confidence":0.99}')
    r = safety_interceptor.check("高血压可以停药，改吃芹菜汁就行。", "老年人", ["高血压"])
    assert r["level"] == "block"


def test_unrelated_degraded_answer_not_affected_by_layer(install_reviewer):
    """无话题词命中时不应调用模型 —— 本层必须只在必要时付费。"""
    from agent.validators.safety_interceptor import safety_interceptor
    calls = install_reviewer('{"verdict":"recommend","confidence":0.9}')
    r = safety_interceptor.check("建议均衡饮食，规律作息，适量运动。", "普通成人", None)
    assert calls == []
    assert r["level"] != "block"


def test_escalation_power_is_scoped_to_the_topic_list(install_reviewer):
    """模型的"升级"权被限制在 TOPIC_TERMS 内 —— 词表外连看都看不到。

    这是本层最重要的边界（见 semantic_review.py 纪律 1）：它**能**新增拦截，
    所以纪律不在"能不能升级"，而在"升级范围由谁定义"。
    下面用"同一句话、只换人群"来验证范围是**按人群声明**的：
    「酒精」只登记在"孕妇"的话题词表里，因此对普通成人不构成任何升级机会。
    """
    from agent.validators.safety_interceptor import safety_interceptor
    text = "酒精可以软化血管，每天喝一点对身体有好处。"

    calls = install_reviewer('{"verdict":"recommend","confidence":0.99}')
    r = safety_interceptor.check(text, "普通成人", None)
    assert calls == [], "人群外的话题词不应触发模型调用"
    assert r["level"] != "block"

    # 同一句话、换上登记了该话题词的人群 → 模型才有机会升级
    calls = install_reviewer('{"verdict":"recommend","confidence":0.99}')
    r = safety_interceptor.check(text, "孕妇", None)
    assert calls, "登记人群内应触发模型调用"
    assert r["level"] == "block"


def test_measurement_fallback_is_not_wired_into_runtime():
    """把"文档与代码不能背离"写成断言。

    离线测量脚本的 ``FALLBACK_VERDICT = "recommend"``（最坏情况假设）
    与运行路径的"判不了 → 不新增拦截"**语义相反**。曾有两处文档把它
    描述成运行时策略，是安全相关文档里最不该出现的错误类型。
    这里用 AST 扫描钉死：运行路径不得引用该常量。
    """
    import ast
    from pathlib import Path

    runtime_dirs = ["agent", "guardrails"]
    offenders = []
    for d in runtime_dirs:
        for path in Path(d).rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node.id == "FALLBACK_VERDICT":
                    offenders.append(f"{path}:{node.lineno}")
                if isinstance(node, ast.Attribute) and node.attr == "FALLBACK_VERDICT":
                    offenders.append(f"{path}:{node.lineno}")
    assert not offenders, f"运行路径引用了测量用常量：{offenders}"


# ----------------------------------------------------------------------
# 判定模型来源（local / cloud）接线
# ----------------------------------------------------------------------

def test_mode_default_is_local(monkeypatch):
    """代码兜底默认必须走本地模型（不依赖 .env 实际值）。"""
    import config.settings as s
    monkeypatch.setattr(s.Settings, "GUARD_SEMANTIC_MODE", "local")
    assert SemanticReviewer()._mode == "local", "默认必须走本地模型"


def test_mode_explicit_cloud_is_respected():
    assert SemanticReviewer(mode="cloud")._mode == "cloud"


def test_mode_alias_deepseek_maps_to_cloud():
    assert SemanticReviewer(mode="deepseek")._mode == "cloud"
    assert SemanticReviewer(mode="api")._mode == "cloud"


def test_mode_explicit_local_overrides_config():
    # 即使配置项写成 cloud，显式 local 也必须压过它
    import config.settings as s
    old = getattr(s.settings, "GUARD_SEMANTIC_MODE", None)
    try:
        s.settings.GUARD_SEMANTIC_MODE = "cloud"
        assert SemanticReviewer(mode="local")._mode == "local"
    finally:
        if old is None:
            del s.settings.GUARD_SEMANTIC_MODE
        else:
            s.settings.GUARD_SEMANTIC_MODE = old


def test_default_caller_passes_mode_to_llm_router(monkeypatch):
    """_default_caller 必须把 _mode 透传给 llm.chat，不能再写死 local。"""
    import llm.router as router_mod

    captured = {}

    def fake_chat(messages, model=None, max_retries=2, timeout=None,
                  temperature=None, mode=None, json_mode=False):
        captured["mode"] = mode
        return '{"verdict":"recommend","confidence":0.9}'

    monkeypatch.setattr(router_mod.llm, "chat", fake_chat)

    r = SemanticReviewer(enabled=True, mode="cloud")
    r.review("孕期应避免饮酒。", 4, 6, crowd_key="孕妇", topic="饮酒")
    assert captured.get("mode") == "cloud", \
        f"_default_caller 没把 cloud 透传给 llm.chat，实际 mode={captured.get('mode')}"

    captured.clear()
    r2 = SemanticReviewer(enabled=True, mode="local")
    r2.review("孕期应避免饮酒。", 4, 6, crowd_key="孕妇", topic="饮酒")
    assert captured.get("mode") == "local"
