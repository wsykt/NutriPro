"""WP-04：个人数据即时取数问答（AI 单测）。

覆盖口径（对应 docs/181 WP-04 验收）：
1. 问句 → 时间窗/意图识别（20 条问句，取数"取哪一段"必须 100% 正确）；
2. 有记录时事实正确、无记录时明确回答"无记录"（不编造）；
3. 取数失败 → 降级快照并标注"数据可能不完整"，不得说成"无记录"；
4. 新增只读工具不出现在写能力里；
5. chat() 对纯取数问句走确定性回答（不经过 LLM），带建议的问句只注入事实块。
"""
from datetime import date

import pytest

from agent import data_tools

TODAY = date(2026, 11, 13)  # 周五；本周起点 11-09，上周 11-02~11-08


# ----------------------------------------------------------------------
# 数据夹具
# ----------------------------------------------------------------------

def _diet_day(food="米饭", kcal=520, meal_type="午餐", eat_date="2026-11-12"):
    return {
        "days": 1,
        "since": eat_date,
        "until": eat_date,
        "meal_count": 1,
        "recorded_days": 1,
        "meals": [{
            "meal_id": 1,
            "eat_date": eat_date,
            "meal_type": meal_type,
            "kcal": kcal,
            "protein_g": 12.5,
            "fat_g": 3.2,
            "carb_g": 108.0,
            "items": [{"food_name": food, "eat_weight_g": 200,
                       "kcal": kcal, "protein_g": 12.5, "fat_g": 3.2, "carb_g": 108.0}],
        }],
        "totals": {"kcal": kcal, "protein_g": 12.5, "fat_g": 3.2, "carb_g": 108.0},
    }


def _diet_empty():
    return {"days": 1, "since": "2026-11-12", "until": "2026-11-12",
            "meal_count": 0, "recorded_days": 0, "meals": [],
            "totals": {"kcal": 0, "protein_g": 0, "fat_g": 0, "carb_g": 0}}


def _exercise(records=None):
    return {
        "days": 7, "since": "2026-11-07", "until": "2026-11-13",
        "records": records if records is not None else [
            {"record_date": "2026-11-12", "exercise_type": "跑步",
             "duration_min": 30, "calories_burned": 300, "status": "approved"},
        ],
        "summary": {"sessions": 1, "recorded_days": 1, "approved_sessions": 1,
                    "approved_duration_min": 30, "approved_calories_burned": 300},
    }


def _body():
    return {
        "days": 30, "since": "2026-10-15", "until": "2026-11-13",
        "series": [{"date": "2026-11-12", "weight_kg": 68.5, "bmi": 22.1, "bmr": 1560}],
        "summary": {"points": 1, "first_weight_kg": 70.0, "last_weight_kg": 68.5,
                    "delta_weight_kg": -1.5},
    }


def _adherence():
    return {
        "days": 30, "since": "2026-10-15", "until": "2026-11-13",
        "diet": {"recorded_days": 12, "coverage": 0.4, "current_streak_days": 3,
                 "meal_count": 30, "avg_kcal_per_recorded_day": 1500,
                 "totals": {"kcal": 18000, "protein_g": 600, "fat_g": 500, "carb_g": 1800}},
        "exercise": {"recorded_days": 8, "coverage": 0.267, "approved_sessions": 6,
                     "target_sessions_per_week": 5, "target_days": 22,
                     "met_target": False, "current_streak_days": 0},
        "missing_recent_days": ["2026-11-10", "2026-11-11"],
        "note": "没记录≠没吃/没运动；覆盖率只反映记录行为",
    }


def _compare():
    return {
        "days": 7, "compare_days": 7,
        "current": {"since": "2026-11-07", "until": "2026-11-13", "meal_count": 3,
                    "recorded_days": 3, "avg_kcal_per_recorded_day": 1500,
                    "totals": {"kcal": 4500, "protein_g": 150, "fat_g": 90, "carb_g": 600}},
        "previous": {"since": "2026-10-31", "until": "2026-11-06", "meal_count": 5,
                     "recorded_days": 5, "avg_kcal_per_recorded_day": 1700,
                     "totals": {"kcal": 8500, "protein_g": 250, "fat_g": 140, "carb_g": 1000}},
        "delta": {"avg_kcal_per_recorded_day": -200.0, "recorded_days": -2},
    }


def _patch_tools(monkeypatch, **overrides):
    """把取数层替换成内存桩（不碰 HTTP）。"""
    defaults = {
        "diet_recent_range": lambda uid, days=1, end_date=None: _diet_day(),
        "exercise_recent_range": lambda uid, days=7, end_date=None: _exercise(),
        "body_trend_range": lambda uid, days=30, end_date=None: _body(),
        "diet_compare": lambda uid, days=7, compare_days=None, end_date=None: _compare(),
        "adherence_stats": lambda uid, days=30, exercise_target_per_week=5, end_date=None: _adherence(),
    }
    defaults.update(overrides)
    for name, fn in defaults.items():
        monkeypatch.setattr(data_tools, name, fn)


# ----------------------------------------------------------------------
# 1. 问句 → 时间窗/意图（20 条）
# ----------------------------------------------------------------------

WINDOW_CASES = [
    # (问句, 期望 kind, 期望 start, 期望 end, 期望天数)
    ("我昨天吃了什么", "diet", date(2026, 11, 12), date(2026, 11, 12), 1),
    ("昨天早餐吃了什么", "diet", date(2026, 11, 12), date(2026, 11, 12), 1),
    ("前天晚上吃了啥", "diet", date(2026, 11, 11), date(2026, 11, 11), 1),
    ("大前天吃了什么", "diet", date(2026, 11, 10), date(2026, 11, 10), 1),
    ("我今天吃了几餐", "diet", date(2026, 11, 13), date(2026, 11, 13), 1),
    ("3天前吃了什么", "diet", date(2026, 11, 10), date(2026, 11, 10), 1),
    ("最近7天我吃了什么", "diet", date(2026, 11, 7), date(2026, 11, 13), 7),
    ("近三天饮食记录", "diet", date(2026, 11, 11), date(2026, 11, 13), 3),
    ("上周饮食记录有多少", "diet", date(2026, 11, 2), date(2026, 11, 8), 7),
    ("我今天摄入多少热量", "diet", date(2026, 11, 13), date(2026, 11, 13), 1),
    ("这周运动了几次", "exercise", date(2026, 11, 9), date(2026, 11, 13), 5),
    ("上周运动几次", "exercise", date(2026, 11, 2), date(2026, 11, 8), 7),
    ("最近15天运动记录", "exercise", date(2026, 10, 30), date(2026, 11, 13), 15),
    ("昨天运动了吗", "exercise", date(2026, 11, 12), date(2026, 11, 12), 1),
    ("最近一周体重变化", "body", date(2026, 11, 7), date(2026, 11, 13), 7),
    ("近30天体重记录", "body", date(2026, 10, 15), date(2026, 11, 13), 30),
    ("最近一个月体脂变化", "body", date(2026, 10, 15), date(2026, 11, 13), 30),
    ("我最近记录坚持得怎么样", "adherence", date(2026, 10, 15), date(2026, 11, 13), 30),
    ("最近30天有没有漏记", "adherence", date(2026, 10, 15), date(2026, 11, 13), 30),
    ("最近7天吃的和之前比有变化吗", "diet_compare", date(2026, 11, 7), date(2026, 11, 13), 7),
]


@pytest.mark.parametrize("question,kind,start,end,days", WINDOW_CASES)
def test_question_resolves_to_expected_window(question, kind, start, end, days):
    q = data_tools.resolve_query(question, today=TODAY)
    assert q is not None, f"未识别为取数问句: {question}"
    assert q["kind"] == kind, f"{question} 意图错: {q['kinds']}"
    assert q["window"]["start"] == start
    assert q["window"]["end"] == end
    assert q["window"]["days"] == days


def test_resolve_query_rejects_plan_requests():
    """要方案/要食谱不是取数问句——不能把"今天吃什么"答成今天吃了什么。"""
    assert data_tools.resolve_query("给我一份减脂食谱", today=TODAY) is None
    assert data_tools.resolve_query("今天吃什么好", today=TODAY) is None
    assert data_tools.resolve_query("推荐点高蛋白的午餐", today=TODAY) is None


def test_pure_lookup_vs_advice():
    pure = data_tools.resolve_query("我昨天吃了什么", today=TODAY)
    advice = data_tools.resolve_query("我昨天吃的健康吗，怎么改善", today=TODAY)
    assert pure["pure_lookup"] is True
    assert advice is not None and advice["pure_lookup"] is False


# ----------------------------------------------------------------------
# 2. 取数与渲染
# ----------------------------------------------------------------------

def test_render_diet_day_has_food_and_totals():
    text = data_tools.render_diet_day(_diet_day(), "昨天（2026-11-12）")
    assert "米饭" in text and "200g" in text
    assert "520" in text
    assert "昨天（2026-11-12）" in text


def test_render_exercise_sessions():
    text = data_tools.render_exercise(_exercise(), "近 7 天")
    assert "跑步" in text and "30 分钟" in text and "已通过" in text


def test_render_body_latest_and_delta():
    text = data_tools.render_body(_body(), "近 30 天")
    assert "68.5" in text and "70" in text and "-1.5" in text


def test_render_adherence_flags_missing_days():
    text = data_tools.render_adherence(_adherence(), "近 30 天")
    assert "12 天有记录" in text
    assert "未达标" in text
    assert "2026-11-10" in text
    assert "没记录不等于没吃" in text


def test_render_diet_compare_delta():
    text = data_tools.render_diet_compare(_compare(), "近 7 天")
    assert "3 天 vs 5 天" in text
    assert "-200" in text


def test_answer_personal_data_deterministic(monkeypatch):
    _patch_tools(monkeypatch)
    out = data_tools.answer_personal_data(1, "我昨天吃了什么", today=TODAY)
    assert out is not None
    assert "即时取数" in out["response"]
    assert "米饭" in out["response"]
    assert out["degraded"] is False


def test_answer_personal_data_advice_only_injects(monkeypatch):
    _patch_tools(monkeypatch)
    assert data_tools.answer_personal_data(1, "我昨天吃的健康吗，怎么改善", today=TODAY) is None
    ctx = data_tools.build_personal_data_context(1, "我昨天吃的健康吗，怎么改善", today=TODAY)
    assert ctx is not None and "米饭" in ctx["text"]


def test_empty_records_says_no_record(monkeypatch):
    _patch_tools(monkeypatch,
                 diet_recent_range=lambda uid, days=1, end_date=None: _diet_empty())
    out = data_tools.answer_personal_data(1, "我昨天吃了什么", today=TODAY)
    assert "无记录" in out["response"]
    assert "米饭" not in out["response"]
    assert out["degraded"] is False


def test_tool_failure_degrades_and_never_says_no_record(monkeypatch):
    """取数失败必须说"取不到"，不能等同于"没有记录"。"""
    _patch_tools(monkeypatch,
                 diet_recent_range=lambda uid, days=1, end_date=None: None)
    out = data_tools.answer_personal_data(
        1, "我昨天吃了什么", today=TODAY,
        snapshot={"today_diet_total": {"kcal": 1800}})
    assert out["degraded"] is True
    assert "数据可能不完整" in out["response"]
    assert "无法确认" in out["response"]
    assert "无记录" not in out["response"]
    assert "1800" in out["response"]  # 快照兜底


def test_tool_exception_is_swallowed(monkeypatch):
    def _boom(*a, **k):
        raise RuntimeError("connector exploded")

    _patch_tools(monkeypatch, exercise_recent_range=_boom)
    out = data_tools.answer_personal_data(1, "这周运动了几次", today=TODAY)
    assert out["degraded"] is True
    assert "数据可能不完整" in out["response"]


def test_env_flag_disables_stage(monkeypatch):
    _patch_tools(monkeypatch)
    monkeypatch.setenv("PERSONAL_DATA_QA_ENABLED", "false")
    assert data_tools.build_personal_data_context(1, "我昨天吃了什么", today=TODAY) is None


def test_range_helpers_forward_end_date(monkeypatch):
    captured = {}

    def fake_call(name, **kwargs):
        captured[name] = kwargs
        return {"days": kwargs.get("days")}

    monkeypatch.setattr(data_tools, "_connector_call", fake_call)
    data_tools.diet_recent_range(7, days=1, end_date="2026-11-12")
    data_tools.exercise_recent_range(7, days=7, end_date="2026-11-12")
    data_tools.body_trend_range(7, days=30, end_date="2026-11-12")
    data_tools.diet_compare(7, days=7, end_date="2026-11-12")
    data_tools.adherence_stats(7, days=30, end_date="2026-11-12")
    assert captured["diet_recent"]["end_date"] == "2026-11-12"
    assert captured["exercise_recent"]["end_date"] == "2026-11-12"
    assert captured["body_trend"]["end_date"] == "2026-11-12"
    assert captured["diet_compare"]["end_date"] == "2026-11-12"
    assert captured["adherence_stats"]["end_date"] == "2026-11-12"


# ----------------------------------------------------------------------
# 3. 只读工具边界
# ----------------------------------------------------------------------

def test_new_read_tools_have_no_write_capability():
    read_tools = {s["name"] for s in data_tools.tool_schemas()}
    assert {"get_diet_compare", "get_adherence_stats"} <= read_tools
    assert "add_exercise_record" not in read_tools
    for schema in data_tools.tool_schemas():
        props = schema["parameters"].get("properties", {})
        assert not any("status" in p or "write" in p for p in props)


# ----------------------------------------------------------------------
# 4. orchestrator 接线
# ----------------------------------------------------------------------

class _FakeStore:
    def __init__(self):
        self.messages = []

    def get_context(self, *a, **k):
        return []

    def add_message(self, cid, role, content):
        self.messages.append((role, content))


def _bare_orchestrator(monkeypatch, personal_deterministic=True):
    from agent.orchestrator import AgentOrchestrator

    orch = AgentOrchestrator()
    monkeypatch.setattr(orch, "_stage_extract_memory", lambda *a, **k: None)
    monkeypatch.setattr(orch, "_build_context", lambda *a, **k: "ctx")
    monkeypatch.setattr(orch, "_get_knowledge_context", lambda *a, **k: ("", []))
    monkeypatch.setattr(orch, "_stage_nlu_parse", lambda *a, **k: "")
    monkeypatch.setattr(orch, "_stage_conversation",
                        lambda uid, msg, cid, snap: cid or "c-personal")
    monkeypatch.setattr(orch, "_store", _FakeStore())
    monkeypatch.setattr(orch, "_record_stat", lambda *a, **k: None)
    monkeypatch.setattr(orch, "_stage_post_process", lambda text, provider: text)
    monkeypatch.setattr(orch, "_guard_qa_response", lambda text, **kw: text)
    monkeypatch.setattr(orch, "_try_capability", lambda *a, **k: None)
    monkeypatch.setattr(orch, "_mode_router", None)
    monkeypatch.setattr(orch, "_get_fewshot_context", lambda *a, **k: "")

    def fake_llm(messages, message, snapshot, force_fallback):
        return "llm-answer", "deepseek", 1

    monkeypatch.setattr(orch, "_stage_llm_call", fake_llm)
    return orch


def test_chat_short_circuits_pure_lookup(monkeypatch):
    _patch_tools(monkeypatch)
    orch = _bare_orchestrator(monkeypatch)
    out = orch.chat(user_id=1, message="我昨天吃了什么", health_snapshot={})
    assert out["provider"] == "data_tools"
    assert out["mode"] == "personal_data"
    assert out["route"] == "personal_data_diet"
    assert "米饭" in out["response"]
    assert out["_meta"]["personal_data"]["degraded"] is False


def test_chat_non_lookup_still_goes_to_llm(monkeypatch):
    _patch_tools(monkeypatch)
    orch = _bare_orchestrator(monkeypatch)
    out = orch.chat(user_id=1, message="帮我解释一下基础代谢", health_snapshot={})
    assert out["provider"] == "deepseek"
    assert out["response"] == "llm-answer"


def test_chat_injects_facts_for_advice_question(monkeypatch):
    _patch_tools(monkeypatch)
    orch = _bare_orchestrator(monkeypatch)
    captured = {}

    def fake_llm(messages, message, snapshot, force_fallback):
        captured["messages"] = messages
        return "llm-answer", "deepseek", 1

    monkeypatch.setattr(orch, "_stage_llm_call", fake_llm)
    out = orch.chat(user_id=1, message="我昨天吃的健康吗，怎么改善", health_snapshot={})
    assert out["provider"] == "deepseek"
    assert out["_meta"]["personal_data"]["pure_lookup"] is False
    joined = "\n".join(str(m.get("content", "")) for m in captured["messages"])
    assert "米饭" in joined, "带建议的问句必须把事实注入 prompt"


# ----------------------------------------------------------------------
# docs/209 一餐记录闭环：解释必须引用实算值 / 覆盖率 / 计算版本
# ----------------------------------------------------------------------

def _diet_day_with_evidence(complete=True):
    diet = _diet_day()
    if complete:
        coverage = {"items_total": 1, "items_counted": 1, "items_unresolved": 0,
                    "complete": True, "limitations": []}
    else:
        coverage = {"items_total": 2, "items_counted": 1, "items_unresolved": 1,
                    "complete": False, "limitations": ["food_not_found"]}
    diet["meals"][0]["coverage"] = coverage
    diet["coverage"] = coverage
    diet["calculation"] = {
        "calc_version": "nc-deadbeef",
        "rules_version": "rules-1",
        "unit_policy_version": "unit-1",
        "state_policy_version": "state-1",
    }
    return diet


def test_render_diet_day_cites_actual_values_and_calc_version():
    text = data_tools.render_diet_day(_diet_day_with_evidence(True), "今天")
    assert "520" in text, "必须引用这次实算的热量"
    assert "12.5" in text, "必须引用这次实算的蛋白"
    assert "计算版本 nc-deadbeef" in text, "必须带出计算版本"
    assert "数据完整" in text
    assert "不要改用估算值" in text


def test_render_diet_day_flags_partial_data_without_filling_zero():
    text = data_tools.render_diet_day(_diet_day_with_evidence(False), "今天")
    assert "部分数据缺失" in text
    assert "1 项缺少可用营养数据" in text
    assert "没有用估算值填充" in text
    assert "部分数据缺失" in text, "回答约束必须明确要求如实说明"


def test_fallback_diet_answer_uses_real_totals_and_coverage():
    from local_fallback_engine import fallback_engine

    text = fallback_engine._answer_diet("这餐营养怎么样", {
        "today_diet_total": {
            "total_calories_kcal": 520,
            "total_protein_g": 12.5,
            "total_fat_g": 3.2,
            "total_carb_g": 108.0,
            "coverage": {"items_total": 1, "items_counted": 1, "items_unresolved": 0,
                         "complete": True},
            "calculation": {"calc_version": "nc-deadbeef"},
        }
    })
    assert "520" in text
    assert "12.5" in text
    assert "数据完整" in text
    assert "计算版本：nc-deadbeef" in text


def test_fallback_diet_answer_marks_partial_and_skips_judgement():
    from local_fallback_engine import fallback_engine

    text = fallback_engine._answer_diet("这餐营养怎么样", {
        "today_diet_total": {
            "total_calories_kcal": 520,
            "coverage": {"items_total": 2, "items_counted": 1, "items_unresolved": 1,
                         "complete": False},
            "calculation": {"calc_version": "nc-deadbeef"},
        }
    })
    assert "部分数据缺失" in text
    assert "暂不判断偏高/偏低" in text
    assert "偏高" not in text.replace("暂不判断偏高/偏低", "")


def test_fallback_diet_answer_no_records_does_not_treat_zero_as_intake():
    from local_fallback_engine import fallback_engine

    text = fallback_engine._answer_diet("今天吃得怎么样", {
        "today_diet_total": {
            "total_calories_kcal": 0,
            "coverage": {"items_total": 0, "items_counted": 0, "items_unresolved": 0,
                         "complete": True, "state": "no_records"},
            "calculation": {"calc_version": "nc-deadbeef"},
        }
    })
    assert "今日无饮食记录，未做摄入判断" in text
    assert "实算摄入 0 kcal" not in text
    assert "偏低" not in text, "无记录不能推出摄入不足"
    # 注意别用 "数据完整" 做断言：本句前缀是"数据完整性："，会误伤。
    assert "项可计，数据完整" not in text, "无记录不能报成数据完整"


def test_render_diet_day_no_records_is_not_reported_as_complete():
    diet = _diet_day_with_evidence(True)
    coverage = {"items_total": 0, "items_counted": 0, "items_unresolved": 0,
                "complete": True, "state": "no_records", "limitations": ["NO_RECORDS"]}
    diet["meals"][0]["coverage"] = coverage
    diet["coverage"] = coverage

    text = data_tools.render_diet_day(diet, "今天")
    assert "今日无饮食记录，未做摄入判断" in text
    # 完整分支的文案是"数据完整（n/n 项可计）"；无记录不能出现它。
    assert "数据完整（" not in text


def test_render_diet_evidence_card_cites_values_coverage_and_version():
    ctx = {
        "kind": "diet",
        "window": {"days": 1},
        "degraded": False,
        "data": {"diet": {
            "days": 1,
            "totals": {"kcal": 520, "protein_g": 12.5, "fat_g": 3.2, "carb_g": 108.0},
            "coverage": {"items_total": 1, "items_counted": 1, "items_unresolved": 0,
                         "complete": True},
            "calculation": {"calc_version": "nc-deadbeef"},
        }},
    }
    card = data_tools.render_diet_evidence(ctx)
    assert "本次实算数据（服务端）" in card
    assert "520" in card and "12.5" in card
    assert "数据完整（1/1 项可计）" in card
    assert "计算版本 nc-deadbeef" in card
    assert "不是估算值" in card


def test_render_diet_evidence_card_marks_partial_and_skips_degraded():
    ctx = {
        "kind": "diet",
        "window": {"days": 1},
        "degraded": False,
        "data": {"diet": {
            "days": 1,
            "totals": {"kcal": 520, "protein_g": 12.5},
            "coverage": {"items_total": 2, "items_counted": 1, "items_unresolved": 1,
                         "complete": False},
            "calculation": {"calc_version": "nc-deadbeef"},
        }},
    }
    card = data_tools.render_diet_evidence(ctx)
    assert "部分数据缺失" in card
    assert "未用估算值补齐" in card
    # 降级取数不追加证据卡，避免拿不完整数据下结论
    assert data_tools.render_diet_evidence(dict(ctx, degraded=True)) == ""


def test_chat_appends_server_evidence_card_for_diet_answer(monkeypatch):
    _patch_tools(monkeypatch)
    orch = _bare_orchestrator(monkeypatch)
    out = orch.chat(user_id=1, message="我昨天吃的健康吗，怎么改善", health_snapshot={})
    response = out["response"]
    assert "本次实算数据（服务端）" in response
    assert "520" in response, "回答末尾必须带本次实算热量，不能只靠模型复述"
    assert "不是估算值" in response
