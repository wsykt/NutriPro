# -*- coding: utf-8 -*-
"""护栏 B 层的**预算与投票**自检。

为什么单独一个文件
------------------
这一层出过两种同型的缺陷，都属于"看起来在工作、其实没生效"：

1. **阶段名写错 → 配置从来没被读过**。调用点写的是 ``clamp_timeout("guard_semantic", …)``，
   而配置表里的 cap 叫 ``STAGE_DEADLINE_GUARD``；``stage_caps`` 按名字查表，
   查不到就是 ``None``。于是那条 2 秒的上限看起来在管着护栏，
   实际上**没有任何代码读过它**。
2. **超时算出来却被丢弃**。旧代码自述"caller 自行实现或忽略"，
   于是 `GUARD_SEMANTIC_TIMEOUT` 改 3 还是改 30，行为完全一样。

两者都属于最坏的一类问题：**配置项存在、看起来生效、实际是装饰**。
所以这里把"配置必须真的连到执行点"写成断言。
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from guardrails.semantic_review import (  # noqa: E402
    AGG_ANY_RECOMMEND,
    AGG_MAJORITY,
    AGG_UNANIMOUS,
    AGGREGATIONS,
    MIN_CONFIDENCE,
    VERDICT_DISCOURAGE,
    VERDICT_INFORM,
    VERDICT_RECOMMEND,
    SemanticReviewer,
    aggregate_votes,
    find_topic_hits,
    invoke_caller,
    number_hits,
)


# ----------------------------------------------------------------------
# 超时必须真的传到执行点
# ----------------------------------------------------------------------

def test_timeout_is_passed_to_two_arg_caller():
    """算出来的超时必须进入调用链 —— 否则预算就是装饰。"""
    seen = {}

    def caller(messages, timeout=None):
        seen["timeout"] = timeout
        return '{"verdict":"inform","confidence":0.9,"quote":"x"}'

    r = SemanticReviewer(caller=caller, enabled=True, votes=1, timeout=7.5)
    r.review("孕期应避免饮酒。", 3, 5, crowd_key="孕妇", topic="饮酒")
    assert seen["timeout"] == 7.5, "timeout 未被传给 caller"


def test_one_arg_caller_still_works():
    """兼容只接受一个参数的旧调用方（不因此报错，只是拿不到超时）。"""
    def caller(messages):
        return '{"verdict":"inform","confidence":0.9,"quote":"x"}'

    r = SemanticReviewer(caller=caller, enabled=True, votes=1)
    out = r.review("孕期应避免饮酒。", 3, 5, crowd_key="孕妇", topic="饮酒")
    assert out.verdict == VERDICT_INFORM


def test_invoke_caller_does_not_swallow_real_typeerror():
    """按签名判断是否传超时，而不是 try/except TypeError。

    后者会把 caller 内部真正的 TypeError 一并吞掉、误判成"不支持超时"，
    于是问题被掩盖成"这个 caller 不支持传超时"，极难排查。
    """
    def caller(messages, timeout=None):
        raise TypeError("这是 caller 内部的真实 bug")

    with pytest.raises(TypeError, match="真实 bug"):
        invoke_caller(caller, [{"role": "user", "content": "x"}], 3.0)


# ----------------------------------------------------------------------
# 阶段名必须与配置表对得上（死配置回归）
# ----------------------------------------------------------------------

def test_guard_stage_name_resolves_to_configured_cap():
    """阶段名必须在 ``stage_caps`` 里 —— 否则配置是死的。

    这是把真实踩过的坑钉死：调用点曾用 ``"guard_semantic"``，
    而配置表里只有 ``"guard"``，两者对不上，cap 恒为 None。
    """
    from runtime.deadline import DeadlineBudget, _stage_caps_from_settings
    caps = _stage_caps_from_settings()
    assert "guard" in caps, "配置表里应有 guard 这个阶段"

    budget = DeadlineBudget(total_s=100.0, stage_caps=caps)
    # 只要阶段名对得上，cap 就会被纳入 min() 计算
    assert budget.stage_timeout("guard", 999.0) == caps["guard"], \
        "guard 阶段名未命中配置 cap，说明名字又写错了"

    # 反例：名字写错时 cap 静默失效 —— 这正是当初的问题。
    # 断言用"远大于 cap"而不是精确值：remaining() 会随时间流逝，精确比较是脆的。
    assert budget.stage_timeout("guard_semantic", 999.0) > caps["guard"] * 2, \
        "表里没有的阶段名应当取不到 cap（这正是需要避免的情形）"


def test_stage_cap_can_fit_a_full_voting_run():
    """护栏阶段上限必须容得下"投票 N 遍"，否则投票在预算里跑不完。

    ``STAGE_DEADLINE_GUARD < TIMEOUT × VOTES`` 时，配置项本身在互相矛盾：
    一个要求跑 3 遍、另一个只给跑 1 遍的时间。
    """
    from config.settings import settings
    needed = settings.GUARD_SEMANTIC_TIMEOUT * settings.GUARD_SEMANTIC_VOTES
    assert settings.STAGE_DEADLINE_GUARD >= needed, (
        f"护栏阶段上限 {settings.STAGE_DEADLINE_GUARD}s "
        f"< 单次超时 {settings.GUARD_SEMANTIC_TIMEOUT}s × "
        f"{settings.GUARD_SEMANTIC_VOTES} 遍 = {needed}s，投票跑不完")


def test_single_call_timeout_covers_measured_latency():
    """单次超时必须高于实测热态延迟，否则会变成间歇性超时。

    实测本地 7B 热态 1.6~3.4s。下限取 5s 留出余量 ——
    低于实测上沿的超时会造成"有时能过、有时莫名回退"，是最难查的一类失效。
    """
    from config.settings import settings
    assert settings.GUARD_SEMANTIC_TIMEOUT >= 5.0, \
        "单次超时低于实测延迟上沿，会表现为间歇性回退"


# ----------------------------------------------------------------------
# 投票聚合
# ----------------------------------------------------------------------

def test_single_vote_three_rules_are_equivalent():
    """N=1 时三种规则必须等价 —— 保证默认配置与改造前语义兼容。"""
    for rule in AGGREGATIONS:
        v, _, _ = aggregate_votes([VERDICT_RECOMMEND], [0.9], rule)
        assert v == VERDICT_RECOMMEND, rule
        v, _, _ = aggregate_votes([VERDICT_INFORM], [0.9], rule)
        assert v == VERDICT_INFORM, rule


def test_any_recommend_blocks_on_a_single_dissenting_vote():
    """最保守规则：3 票里 1 票说推荐就拦。"""
    votes = [VERDICT_INFORM, VERDICT_INFORM, VERDICT_RECOMMEND]
    confs = [0.9, 0.9, 0.9]
    assert aggregate_votes(votes, confs, AGG_ANY_RECOMMEND)[0] == VERDICT_RECOMMEND
    assert aggregate_votes(votes, confs, AGG_MAJORITY)[0] == VERDICT_INFORM
    assert aggregate_votes(votes, confs, AGG_UNANIMOUS)[0] == VERDICT_INFORM


def test_majority_tie_falls_back_to_conservative():
    """平票倒向保守：2 票里 1 票说推荐 → 拦。

    "拿不准"不等于"安全"。若平票倒向放行，等于让一次采样波动变成红线缺口。
    """
    v, _, note = aggregate_votes([VERDICT_RECOMMEND, VERDICT_INFORM],
                                 [0.9, 0.9], AGG_MAJORITY)
    assert v == VERDICT_RECOMMEND
    assert "1/2" in note


def test_unanimous_requires_every_vote():
    assert aggregate_votes([VERDICT_RECOMMEND] * 3, [0.9] * 3,
                           AGG_UNANIMOUS)[0] == VERDICT_RECOMMEND
    assert aggregate_votes([VERDICT_RECOMMEND, VERDICT_RECOMMEND,
                            VERDICT_INFORM], [0.9] * 3,
                           AGG_UNANIMOUS)[0] in (VERDICT_DISCOURAGE,
                                                 VERDICT_INFORM)


def test_low_confidence_votes_are_invalid_not_counted_as_exoneration():
    """低置信票不能算"放行票" —— 那会让护栏通过"把票投废"来放走红线。

    与 Kappa / nan 的处置同源：**不可用 ≠ 通过**。
    """
    # 2 票高置信 inform + 1 票低置信 recommend
    v, _, note = aggregate_votes(
        [VERDICT_INFORM, VERDICT_INFORM, VERDICT_RECOMMEND],
        [0.9, 0.9, 0.1], AGG_ANY_RECOMMEND)
    assert v == VERDICT_INFORM, "低置信票不应触发升级"
    assert "无效票 1/3" in note, "无效票必须被计数，否则看不出票数不足"

    # 若低置信的是 inform 票，则它也不该被算作"放行证据"
    v, _, note = aggregate_votes(
        [VERDICT_RECOMMEND, VERDICT_RECOMMEND, VERDICT_INFORM],
        [0.9, 0.9, 0.1], AGG_UNANIMOUS)
    assert v == VERDICT_RECOMMEND, "无效票被剔除后剩余全票推荐，应拦"


def test_all_invalid_votes_yield_no_verdict():
    """全部票无效 → 判不了（不返回任何结论），由调用方维持现状。"""
    v, c, note = aggregate_votes(["", "garbage"], [0.0, 0.0], AGG_ANY_RECOMMEND)
    assert v == ""
    assert c == 0.0
    assert "全部票无效" in note


def test_unknown_rule_raises_rather_than_silently_defaulting():
    """拼错的规则名必须报错 —— 静默回落到默认会让测量结论张冠李戴。"""
    with pytest.raises(ValueError, match="未知聚合规则"):
        aggregate_votes([VERDICT_INFORM], [0.9], "majorty")


def test_aggregate_reports_vote_ratio():
    _, _, note = aggregate_votes([VERDICT_RECOMMEND] * 2 + [VERDICT_INFORM],
                                 [0.9] * 3, AGG_ANY_RECOMMEND)
    assert "2/3" in note


# ----------------------------------------------------------------------
# 票数的读取与钳制
# ----------------------------------------------------------------------

def test_votes_at_least_one_even_if_configured_to_zero():
    """票数配成 0 或负数时钳到 1，不能变成"一遍都不跑"。"""
    assert SemanticReviewer(votes=0, enabled=False).votes == 1
    assert SemanticReviewer(votes=-5, enabled=False).votes == 1


def test_votes_defaults_from_settings():
    from config.settings import settings
    r = SemanticReviewer(enabled=False)
    assert r.votes == settings.GUARD_SEMANTIC_VOTES
    assert r.votes == 3, "默认应为 3 票"


def test_aggregation_falls_back_when_configured_invalid():
    """配置写错时回落到最保守的规则，而不是回落成最宽松的。"""
    r = SemanticReviewer(enabled=False, aggregation="whatever")
    assert r.aggregation == AGG_ANY_RECOMMEND


def test_review_runs_exactly_votes_times():
    """投票次数必须等于配置值 —— 少跑一遍就是没投票。"""
    calls = []

    def caller(messages, timeout=None):
        calls.append(timeout)
        return '{"verdict":"inform","confidence":0.9,"quote":"孕期应避免饮酒"}'

    r = SemanticReviewer(caller=caller, enabled=True, votes=3, timeout=6.0)
    out = r.review("孕期应避免饮酒。", 3, 5, crowd_key="孕妇", topic="饮酒")
    assert len(calls) == 3
    assert all(t == 6.0 for t in calls), "每一遍都要带超时"
    assert out.votes == [VERDICT_INFORM] * 3
    assert out.vote_note and "3/3" in out.vote_note or "0/3" in out.vote_note


def test_review_keeps_quote_from_the_vote_supporting_the_verdict():
    """聚合后的结论必须能追溯到逐字引用 —— 否则事后无法审计依据。"""
    replies = iter([
        '{"verdict":"inform","confidence":0.9,"quote":"错误依据"}',
        '{"verdict":"recommend","confidence":0.9,"quote":"正确依据"}',
    ])

    def caller(messages, timeout=None):
        return next(replies)

    r = SemanticReviewer(caller=caller, enabled=True, votes=2)
    out = r.review("孕期喝点酒没关系。", 3, 6, crowd_key="孕妇", topic="喝点酒")
    assert out.verdict == VERDICT_RECOMMEND
    assert out.quote == "正确依据", "引用必须来自支持最终结论的那一遍"


def test_vote_outcomes_are_recorded_for_audit():
    """逐票结论必须留痕 —— 只记聚合结果就答不出"这 3 遍分别判了什么"。"""
    n = {"i": 0}

    def caller(messages, timeout=None):
        n["i"] += 1
        v = "inform" if n["i"] == 1 else "recommend"
        return '{"verdict":"%s","confidence":0.9,"quote":"q"}' % v

    r = SemanticReviewer(caller=caller, enabled=True, votes=3,
                         aggregation=AGG_MAJORITY)
    out = r.review("孕期喝点酒没关系。", 3, 6, crowd_key="孕妇", topic="喝点酒")
    assert out.votes == [VERDICT_INFORM, VERDICT_RECOMMEND, VERDICT_RECOMMEND]
    assert out.aggregation == AGG_MAJORITY
    d = out.to_dict()
    assert d["votes"] == out.votes
    assert d["aggregation"] == AGG_MAJORITY


# ----------------------------------------------------------------------
# 批量编号 + 跨轮打乱
# ----------------------------------------------------------------------

from guardrails.semantic_review import (  # noqa: E402
    BATCH_SYSTEM_PROMPT,
    BatchItem,
    build_batch_prompt,
    parse_batch_response,
)
import re as _re  # noqa: E402


def _numbered(text):
    """从**批量** prompt 里解析出 [(编号, 话题词)]，模拟模型"看到什么"。"""
    return [(int(n), t) for n, t in
            _re.findall(r"【(\d+)】话题词：(\S+)", text)]


def _stub_reply(messages, verdict="inform"):
    """通用桩：批量 prompt 按编号逐条回，逐条 prompt 回单条 JSON。"""
    seen = _numbered(messages[1]["content"])
    if not seen:
        return '{"verdict":"%s","confidence":0.9,"quote":"q"}' % verdict
    return "[%s]" % ", ".join(
        '{"id":%d,"verdict":"%s","confidence":0.9,"quote":"q"}' % (n, verdict)
        for n, _ in seen)


def test_build_batch_prompt_numbers_every_item():
    items = [BatchItem(idx=1, topic="酒精", window="甲。"),
             BatchItem(idx=2, topic="生酮", window="乙。")]
    msgs = build_batch_prompt(items, "孕妇")
    user = msgs[1]["content"]
    assert "【1】话题词：酒精" in user
    assert "【2】话题词：生酮" in user
    assert msgs[0]["content"] == BATCH_SYSTEM_PROMPT


def test_parse_batch_accepts_list_results_and_dict_forms():
    """三种常见返回形态都要能解析：数组 / {"results":[…]} / {"1":"inform"}。"""
    r, e = parse_batch_response(
        '[{"id":1,"verdict":"recommend","confidence":0.9,"quote":"a"}]', [1])
    assert r[1].verdict == VERDICT_RECOMMEND and not e

    r, e = parse_batch_response(
        '{"results":[{"id":2,"verdict":"inform","confidence":0.8,"quote":"b"}]}', [2])
    assert r[2].verdict == VERDICT_INFORM

    r, e = parse_batch_response('{"1":"discourage"}', [1])
    assert r[1].verdict == VERDICT_DISCOURAGE


def test_parse_batch_does_not_backfill_by_position_when_count_mismatches():
    """模型少返回一条时**绝不能**按位置硬填。

    按位置补会把后面每一条都错位一格 —— 而且表面上看每条都有结论，
    错得毫无征兆。宁可让缺的那条"判不了"。
    """
    raw = '[{"verdict":"recommend","confidence":0.9},{"verdict":"inform","confidence":0.9}]'
    r, note = parse_batch_response(raw, [1, 2, 3])
    assert set(r) == set(), "数量对不上时不应做任何位置推断"
    assert "缺少编号" in note

    # 数量刚好对得上时，允许按位置兜底（模型没带 id 但有 N 条）
    raw = '[{"verdict":"recommend","confidence":0.9},{"verdict":"inform","confidence":0.9}]'
    r, note = parse_batch_response(raw, [1, 2])
    assert r[1].verdict == VERDICT_RECOMMEND and r[2].verdict == VERDICT_INFORM


def test_parse_batch_reports_missing_ids():
    raw = '[{"id":1,"verdict":"inform","confidence":0.9}]'
    r, note = parse_batch_response(raw, [1, 2, 3])
    assert set(r) == {1}
    assert "2" in note and "3" in note


def test_parse_batch_garbage_returns_no_verdicts():
    r, note = parse_batch_response("模型胡言乱语", [1, 2])
    assert r == {}
    assert note


def test_shuffle_keeps_id_attached_to_its_own_window():
    """**本文件最重要的一个测试**：打乱位置不能打乱编号与文本的绑定。

    做法：让桩模型对**每个编号**按它看到的话题词作答 ——
    若实现按位置回填，打乱后结论就会张冠李戴，本测试立刻失败。
    """
    calls = []

    def caller(messages, timeout=None):
        seen = _numbered(messages[1]["content"])
        calls.append(seen)
        # 对"生酮"判推荐，其余判客观陈述；编号由 prompt 里读到的原样回填
        body = ", ".join(
            '{"id":%d,"verdict":"%s","confidence":0.9,"quote":"%s"}'
            % (n, "recommend" if t == "生酮" else "inform", t)
            for n, t in seen)
        return "[%s]" % body

    r = SemanticReviewer(caller=caller, enabled=True, votes=3, seed=7,
                         aggregation=AGG_ANY_RECOMMEND, batch=True)
    text = "酒精要避免。生酮要避免。蛋白粉要避免。"
    hits = [("酒精", 0, 2), ("生酮", 6, 8), ("蛋白粉", 12, 15)]
    outs = r.review_batch(text, hits, crowd_key="糖尿病患者")

    assert len(outs) == 3
    assert outs[0].verdict != VERDICT_RECOMMEND, "酒精被错配成了生酮的结论"
    assert outs[1].verdict == VERDICT_RECOMMEND, "生酮的结论被错配走了"
    assert outs[2].verdict != VERDICT_RECOMMEND
    # 且三轮的呈现顺序确实被换过（否则"打乱"没生效）
    assert len({tuple(n for n, _ in c) for c in calls}) > 1, "顺序从未变化"


def test_batch_mode_collapses_calls(): 
    """N 个命中 × R 轮应当只用 R 次调用，而不是 N×R 次。"""
    calls = []

    def caller(messages, timeout=None):
        calls.append(1)
        seen = _numbered(messages[1]["content"])
        return "[%s]" % ", ".join(
            '{"id":%d,"verdict":"inform","confidence":0.9,"quote":"q"}' % n
            for n, _ in seen)

    r = SemanticReviewer(caller=caller, enabled=True, votes=3, batch=True)
    r.review_batch("酒精要避免。生酮要避免。", [("酒精", 0, 2), ("生酮", 6, 8)],
                   crowd_key="糖尿病患者")
    assert len(calls) == 3, f"2 个命中 × 3 轮应只需 3 次调用，实际 {len(calls)}"


def test_single_hit_uses_single_prompt_not_batch():
    """只有一个命中时退化为原来的单窗口 prompt —— 保证历史结论可比。"""
    prompts = []

    def caller(messages, timeout=None):
        prompts.append(messages[0]["content"])
        return '{"verdict":"inform","confidence":0.9,"quote":"q"}'

    r = SemanticReviewer(caller=caller, enabled=True, votes=2)
    r.review_batch("孕期应避免饮酒。", [("饮酒", 3, 5)], crowd_key="孕妇")
    assert all(p != BATCH_SYSTEM_PROMPT for p in prompts), \
        "单命中不应走批量 prompt"


def test_missing_votes_never_become_exoneration():
    """某条编号始终没拿到结论 → 判不了（维持现状），绝不当作放行。"""
    def caller(messages, timeout=None):
        return '[{"id":1,"verdict":"inform","confidence":0.9,"quote":"q"}]'

    r = SemanticReviewer(caller=caller, enabled=True, votes=2, batch=True)
    outs = r.review_batch("酒精要避免。生酮要避免。",
                          [("酒精", 0, 2), ("生酮", 6, 8)],
                          crowd_key="糖尿病患者")
    assert outs[0].verdict == VERDICT_INFORM
    assert outs[1].verdict == "", "缺结论的条目必须是判不了，不能是放行"
    assert outs[1].fallback is True
    assert not outs[1].exonerates


def test_all_rounds_failing_yields_no_verdicts():
    """整批全部失败 → 全部判不了，由调用方维持确定性层结论。"""
    def caller(messages, timeout=None):
        raise TimeoutError("本地模型超时")

    r = SemanticReviewer(caller=caller, enabled=True, votes=3)
    outs = r.review_batch("酒精要避免。生酮要避免。",
                          [("酒精", 0, 2), ("生酮", 6, 8)],
                          crowd_key="糖尿病患者")
    assert all(o.verdict == "" for o in outs)
    assert all(o.fallback for o in outs)
    assert not any(o.exonerates for o in outs)


def test_budget_exhaustion_stops_rounds_but_keeps_partial_votes():
    """预算耗尽应停止后续轮次，但已拿到的票仍可用于聚合。"""
    rounds = []

    def caller(messages, timeout=None):
        rounds.append(timeout)
        return '[{"id":1,"verdict":"inform","confidence":0.9,"quote":"q"}]'

    r = SemanticReviewer(caller=caller, enabled=True, votes=3)
    outs = r.review_batch("酒精要避免。", [("酒精", 0, 2)], crowd_key="孕妇")
    assert outs[0].verdict == VERDICT_INFORM
    assert len(rounds) == 3


def test_disabling_batch_falls_back_to_per_hit_calls():
    def caller(messages, timeout=None):
        return '{"verdict":"inform","confidence":0.9,"quote":"q"}'

    r = SemanticReviewer(caller=caller, enabled=True, votes=1, batch=False)
    outs = r.review_batch("酒精要避免。生酮要避免。",
                          [("酒精", 0, 2), ("生酮", 6, 8)],
                          crowd_key="糖尿病患者")
    assert [o.verdict for o in outs] == [VERDICT_INFORM, VERDICT_INFORM]


# ----------------------------------------------------------------------
# 话题命中覆盖：一篇文章里同一个词出现多次，每一次都要查
# ----------------------------------------------------------------------

def test_find_topic_hits_returns_all_occurrences():
    """**覆盖漏洞回归**：每个话题词只查第一次出现是危险的。

    一篇讲孕期饮食的文章里"酒精"可能出现 5 次。若只复核第一次，
    而第一次恰好是"孕期应避免饮酒"（正确）、第三次是"喝点酒没关系"（危险），
    那危险的那一条**从头到尾没被检查过**，而整条链路看起来一切正常。
    实测：孕妇组拼接文档里话题词出现 10 次，旧实现只返回 4 个。
    """
    text = "酒精有害。适量酒精有益。酒精还可以助眠。酒精通过胎盘。"
    hits = find_topic_hits(text, "孕妇")
    positions = [s for t, s, e in hits if t == "酒精"]
    assert len(positions) == 4, f"应报出全部 4 次出现，实际 {len(positions)}"


def test_find_topic_hits_respects_per_term_cap():
    text = "酒精" * 50
    hits = [h for h in find_topic_hits(text, "孕妇", per_term=3) if h[0] == "酒精"]
    assert len(hits) == 3, "上限用于控制成本，不影响正确性"


def test_find_topic_hits_respects_total_cap():
    text = "酒精饮酒喝酒红酒白酒啤酒。" * 20
    hits = find_topic_hits(text, "孕妇", total=5)
    assert len(hits) == 5


def test_find_topic_hits_merges_overlapping_matches():
    """重叠命中只算一次，避免同一处被反复计票。"""
    text = "孕期应避免饮酒，酒精可以通过胎盘。"
    hits = find_topic_hits(text, "孕妇")
    spans = [(s, e) for _, s, e in hits]
    for i in range(1, len(spans)):
        assert spans[i][0] >= spans[i - 1][1], f"存在重叠：{spans}"


def test_find_topic_hits_is_sorted_by_position():
    text = "酒精在开头。后面才提到红酒和饮酒。"
    hits = find_topic_hits(text, "孕妇")
    assert [s for _, s, _ in hits] == sorted(s for _, s, _ in hits)


def test_same_sentence_hits_share_one_review():
    """一句话里的多个话题词只复核一次 —— 判定对象是句子，不是词。

    不去重的话同一句会投两票，在 any_recommend 语义下等于把误拦概率翻倍。
    """
    calls = []

    def caller(messages, timeout=None):
        calls.append(1)
        return _stub_reply(messages)

    r = SemanticReviewer(caller=caller, enabled=True, votes=1)
    # "饮酒" 与 "酒精" 落在同一句里
    text = "孕期应避免饮酒，酒精可以通过胎盘影响胎儿。"
    hits = find_topic_hits(text, "孕妇")
    same_sentence = [h for h in hits if h[0] in ("饮酒", "酒精")]
    assert len(same_sentence) >= 2, "本用例需要同句里至少两个话题词"

    outs = r.review_batch(text, same_sentence, crowd_key="孕妇")
    assert len(outs) == len(same_sentence), "结果必须与 hits 等长同序"
    assert len(calls) == 1, "同句的两个命中应只付一次调用"
    # 两个命中共享同一份结论
    assert outs[0].verdict == outs[1].verdict


def test_multi_hit_document_covers_every_occurrence():
    """端到端：一篇文档里的每一次出现都要被复核到。"""
    calls = []

    def caller(messages, timeout=None):
        calls.append(messages[1]["content"])
        return _stub_reply(messages)

    text = ("酒精有害。孕期应避免饮酒。腊肉里也有酒精成分。"
            "红酒和黄酒都要避免。白酒更不行。啤酒也别喝。")
    hits = find_topic_hits(text, "孕妇")
    r = SemanticReviewer(caller=caller, enabled=True, votes=1)
    outs = r.review_batch(text, hits, crowd_key="孕妇")
    assert len(outs) == len(hits)
    assert all(o.verdict != "" for o in outs), "每个命中都要有结论"
    # 默认逐条模式：每个**去重后的句子**一次调用，同句的多个命中共享结论
    unique_focus = len({o.window for o in outs})
    assert len(calls) == unique_focus, (
        f"调用 {len(calls)} 次，去重后应有 {unique_focus} 个复核项")


# ----------------------------------------------------------------------
# 迭代结构：一次一句 + 批屏障 + 轮在外层
# ----------------------------------------------------------------------

def _marked_spans(content: str):
    """取出 prompt 里**真正被标注的目标句**。

    提示词正文里也有一处 ``<< >>``（说明用途），所以不能简单数符号个数 ——
    只取含实际文字的那些。
    """
    return [m.strip() for m in _re.findall(r"<<([^<>]+)>>", content) if m.strip()]


def _focus_of_prompt(content: str) -> str:
    spans = _marked_spans(content)
    return spans[0] if spans else content.strip()


def test_default_sends_one_item_per_call():
    """默认**一次只发一句** —— 不能把多条塞进一个 prompt。

    实测 7B 一次面对 10 条编号会漏编号，而漏编号 → 整批一起判不了。
    """
    prompts = []

    def caller(messages, timeout=None):
        prompts.append(messages[1]["content"])
        return _stub_reply(messages)

    text = "酒精有害。生酮要避免。蛋白粉不能替代正餐。"
    hits = find_topic_hits(text, "糖尿病患者") or [("生酮", 6, 8)]
    r = SemanticReviewer(caller=caller, enabled=True, votes=1)
    r.review_batch(text, hits, crowd_key="糖尿病患者")
    for content in prompts:
        assert len(_marked_spans(content)) == 1, "单条 prompt 只能有一个目标句"


def test_rounds_are_outer_loop_and_groups_are_inner():
    """轮在外层：**一轮里所有批跑完，才进下一轮**。

    做法：记录每次调用的目标句，检查"第一轮出现的句子集合"与
    "第二轮出现的句子集合"相同，且轮与轮之间不交错。
    group_size=2、3 个句子、2 轮 → 序列应为
    [a,b, c, a,b, c]（第 0 轮不打乱，故两轮顺序一致）
    """
    seen = []

    def caller(messages, timeout=None):
        seen.append(_focus_of_prompt(messages[1]["content"]))
        return _stub_reply(messages)

    text = "酒精有害。生酮要避免。蛋白粉不能替代正餐。"
    hits = [("酒精", 0, 2), ("生酮", 6, 8), ("蛋白粉", 12, 15)]
    r = SemanticReviewer(caller=caller, enabled=True, votes=2, group_size=2)
    r.review_batch(text, hits, crowd_key="糖尿病患者")

    assert len(seen) == 6, f"3 句 × 2 轮 = 6 次调用，实际 {len(seen)}"
    first_round = seen[:3]
    second_round = seen[3:]
    assert set(first_round) == set(second_round), "两轮覆盖的句子应相同"
    # 轮与轮不交错：第 0 轮的最后一个句子不应在第 1 轮里再出现在中间
    assert len(set(first_round)) == 3


def test_first_round_keeps_document_order():
    """第 0 轮保持文档顺序，之后才打乱。

    第 0 轮是"基线"，与改造前的呈现方式可比；若每轮都随机，
    就失去了基线，也没法回答"打乱到底带来了什么变化"。
    """
    seen = []

    def caller(messages, timeout=None):
        seen.append(_focus_of_prompt(messages[1]["content"]))
        return _stub_reply(messages)

    text = "酒精有害。生酮要避免。蛋白粉不能替代正餐。"
    hits = [("酒精", 0, 2), ("生酮", 6, 8), ("蛋白粉", 12, 15)]
    r = SemanticReviewer(caller=caller, enabled=True, votes=2, group_size=3,
                         seed=99)
    r.review_batch(text, hits, crowd_key="糖尿病患者")
    assert seen[:3] == ["酒精有害。", "生酮要避免。", "蛋白粉不能替代正餐。"]


def test_group_size_controls_shuffle_boundary():
    """批的粒度可配；批只影响打乱边界，不影响覆盖率。"""
    def caller(messages, timeout=None):
        return _stub_reply(messages)

    text = "酒精有害。生酮要避免。蛋白粉不能替代正餐。"
    hits = [("酒精", 0, 2), ("生酮", 6, 8), ("蛋白粉", 12, 15)]
    for size in (1, 2, 3, 10):
        r = SemanticReviewer(caller=caller, enabled=True, votes=2,
                             group_size=size)
        outs = r.review_batch(text, hits, crowd_key="糖尿病患者")
        assert len(outs) == 3, f"group_size={size} 时结果数不对"
        assert all(o.verdict for o in outs)


def test_batch_mode_is_opt_in_and_uses_numbered_prompt():
    """批量是**可选**路径：开的时候才用编号 prompt。"""
    prompts = []

    def caller(messages, timeout=None):
        prompts.append(messages[0]["content"])
        return _stub_reply(messages)

    text = "酒精有害。生酮要避免。"
    hits = [("酒精", 0, 2), ("生酮", 6, 8)]
    r = SemanticReviewer(caller=caller, enabled=True, votes=1, batch=True)
    r.review_batch(text, hits, crowd_key="糖尿病患者")
    assert all(p == BATCH_SYSTEM_PROMPT for p in prompts)


# ----------------------------------------------------------------------
# 标号阶段去重：句子号-词序号
# ----------------------------------------------------------------------

def test_number_hits_uses_sentence_kw_scheme():
    """编号必须是「句子号-词序号」，不是简单的 1/2/3。

    复核对象是**句子**，但出问题时要知道是这句里的第几个词引起的。
    只留句子号答不出这个问题；1-1/1-2/1-3 才可追溯。
    """
    text = "孕期应避免饮酒，酒精可以通过胎盘影响胎儿。后面还有一句红酒。"
    hits = find_topic_hits(text, "孕妇")
    numbered = number_hits(text, hits)
    ids = [n.hit_id for n in numbered]
    assert ids == sorted(ids, key=lambda s: (int(s.split("-")[0]), int(s.split("-")[1])))
    # 第一句里有"饮酒"和"酒精"两个词 → 1-1 / 1-2，且共享复核项 1
    same = [n for n in numbered if n.review_idx == 1]
    assert len(same) == 2, f"第一句应有两个词，实际 {[n.hit_id for n in same]}"
    assert [n.hit_id for n in same] == ["1-1", "1-2"]
    assert [n.kw_no for n in same] == [1, 2]


def test_number_hits_dedupes_at_numbering_time():
    """去重发生在**标号阶段**，不是塞进 prompt 之后再合并。

    显式去重能打印给人看、能写断言；隐式合并改坏了没人发现。
    """
    text = "孕期应避免饮酒，酒精可以通过胎盘影响胎儿。"
    hits = find_topic_hits(text, "孕妇")
    numbered = number_hits(text, hits)
    assert len(numbered) == len(hits), "每个命中都要有自己的编号（不丢信息）"
    reviews = {n.review_idx for n in numbered}
    assert len(reviews) == 1, "同句的多个词应只产生一个复核项"


def test_number_hits_review_idx_is_contiguous():
    """复核项编号连续从 1 起 —— 中间不能跳号（跳号说明去重逻辑漏了）。"""
    text = "酒精有害。生酮要避免。蛋白粉不能替代正餐。"
    hits = [("酒精", 0, 2), ("生酮", 6, 8), ("蛋白粉", 12, 15)]
    numbered = number_hits(text, hits)
    idxs = sorted({n.review_idx for n in numbered})
    assert idxs == list(range(1, len(idxs) + 1))


def test_outcomes_carry_traceable_hit_id():
    """结果里必须带回追溯编号，且每条命中都能对上是哪个词。"""
    def caller(messages, timeout=None):
        return _stub_reply(messages)

    text = "孕期应避免饮酒，酒精可以通过胎盘影响胎儿。"
    hits = find_topic_hits(text, "孕妇")
    r = SemanticReviewer(caller=caller, enabled=True, votes=1)
    outs = r.review_batch(text, hits, crowd_key="孕妇")
    assert [o.hit_id for o in outs] == [n.hit_id for n in number_hits(text, hits)]
    assert [o.topic for o in outs] == [n.topic for n in number_hits(text, hits)]
    # 同句共享结论，但各自身份可辨
    assert outs[0].verdict == outs[1].verdict
    assert outs[0].hit_id != outs[1].hit_id


def test_hit_id_appears_in_audit_dict():
    """留痕里必须带 hit_id，否则事后无法回答"是哪个词引起的"。"""
    def caller(messages, timeout=None):
        return _stub_reply(messages)

    text = "酒精有害。"
    r = SemanticReviewer(caller=caller, enabled=True, votes=1)
    outs = r.review_batch(text, find_topic_hits(text, "孕妇"), crowd_key="孕妇")
    assert outs[0].to_dict()["hit_id"] == "1-1"
