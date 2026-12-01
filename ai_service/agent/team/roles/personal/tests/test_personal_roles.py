# -*- coding: utf-8 -*-
"""数据与个人组：配置、适配器、执行器的真实路径测试。

边界（只桩这一层，其余全真跑）
------------------------------
- 外部后端 HTTP：``agent.data_tools._connector_call`` 被替换成内存表。它正是
  ``connectors.call`` 在 data_tools 里的绑定，替换它就等于切断"Java 后端"，
  不触碰任何取数/渲染/校验/统计实现。
- 外部模型：diet_plan / exercise 必须调模型，测试只把 ``chat_json``（``BaseAgent``
  的模型出口）换成固定 JSON，过敏裁剪、人群安全提示补齐、免责声明拼接全部真跑。
  其余角色 0 次模型调用，不需要桩。
- 记忆库 / 主动式库：用 pytest 的 tmp_path 建独立 sqlite，避免污染 data/ 下的
  真实库文件。

不桩的东西：``build_personal_data_context``、``detect_write_intent``、
``validate_diet_items``、``build_weekly_stats``、``sum_nutrients_with_coverage``、
``MemoryStore``、``extract``、``retrieve_knowledge``、``filter_hits``、
``DietPlanAgent._validate_plan``、``ensure_crowd_precautions``、
``ProactiveStore``、``due_state`` 全部真跑。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

AI_SERVICE = Path(__file__).resolve().parents[5]
if str(AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE))

from agent.team.roles.personal import spec  # noqa: E402
from agent.team.team_policy import TeamRunPolicy  # noqa: E402

SUBJECT = 7

# 隔离测试授权：显式放行个人组角色（运行开关默认关闭）
ISOLATED = TeamRunPolicy.isolated([
    "personal.context", "personal.consult", "personal.diet_plan",
    "personal.exercise", "personal.intake", "personal.nutrition",
    "personal.reminder", "personal.report", "personal.memory",
])
PROFILE = {"gender": "male", "age": 30, "crowd_type": "普通成人",
           "height_cm": 175, "weight_kg": 70, "allergies": ""}
FOODS = {"foods": [{"food_id": 1, "food_name": "米饭", "calorie": 116,
                    "food_category": "谷类"}]}


def _meal(day: str, calorie: int = 1800) -> dict:
    return {"eat_date": day, "meal_type": "午餐", "total_calorie": calorie,
            "protein": 60, "fat": 50, "carb": 250}


def _diet(days: int = 7) -> dict:
    dates = [f"2026-11-{9 + i:02d}" for i in range(days)]
    return {"user_id": SUBJECT, "until": dates[-1],
            "meals": [_meal(day) for day in dates]}


class FakeConnector:
    """只替代 HTTP 连接器；记录每一次调用，写连接器一旦被调就立刻失败。"""

    WRITE_NAMES = {"diet_add", "diet_add_batch", "exercise_add", "profile_update",
                   "diet_delete", "diet_update"}

    def __init__(self, data):
        self.data = data
        self.calls = []

    def __call__(self, name, **kwargs):
        self.calls.append((str(name), kwargs))
        if str(name) in self.WRITE_NAMES:
            raise AssertionError(f"适配器不得调用写连接器：{name}")
        return self.data.get(name)


@pytest.fixture
def connector(monkeypatch):
    import agent.data_tools as data_tools
    import agent.write_intent as write_intent

    fake = FakeConnector({
        "user_profile": PROFILE,
        "diet_recent": _diet(),
        "diet_compare": {"current": {}, "previous": {}},
        "exercise_recent": {"user_id": SUBJECT, "records": []},
        "body_trend": {"user_id": SUBJECT, "points": []},
        "adherence_stats": {"user_id": SUBJECT, "diet_days": 7},
        "foods": FOODS,
    })
    monkeypatch.setattr(data_tools, "_connector_call", fake)
    monkeypatch.setattr(data_tools, "_connector_call_tool", fake)
    # 食物库有 10 分钟进程级缓存，测试之间必须清掉，否则会串数据
    monkeypatch.setattr(write_intent, "_food_catalog", None, raising=False)
    monkeypatch.setattr(write_intent, "_food_catalog_at", 0.0, raising=False)
    monkeypatch.setattr(write_intent, "_food_catalog_failed_at", 0.0, raising=False)
    return fake


@pytest.fixture
def memory_store(tmp_path, monkeypatch):
    from config.settings import settings
    from memory import store as store_mod

    path = str(tmp_path / "memories.db")
    monkeypatch.setattr(settings, "LONG_TERM_MEMORY_DB_PATH", path, raising=False)
    store = store_mod.MemoryStore(db_path=path)
    monkeypatch.setattr(store_mod, "memory_store", store)
    return store


@pytest.fixture
def proactive_env(tmp_path, monkeypatch):
    """主动式库落到 tmp；真实 ProactiveStore / due_state 照跑。"""
    from config.settings import settings
    from proactive.store import ProactiveStore

    data_dir = tmp_path / "proactive-data"
    data_dir.mkdir()
    monkeypatch.setattr(settings, "DATA_DIR", str(data_dir), raising=False)
    monkeypatch.setattr(settings, "PROACTIVE_DB_PATH",
                        str(data_dir / "proactive.db"), raising=False)
    store = ProactiveStore()
    # hour=0 让 due_state 与运行时刻无关；通道故意设成 email：验证
    # "到期但通道发不出去"会被单独说明，而不是混进"没到期"。
    store.save_weekly_subscription(SUBJECT, weekday=1, hour=0, channel="email")
    return store


CTX = {"task_id": "t-1", "attempt": 1, "actor_id": SUBJECT,
       "subject_id": SUBJECT, "action": "READ"}


# ------------------------------------------------------------------ 配置

def test_all_specs_valid_and_within_matrix():
    report = spec.validate_all()
    assert report["ok"] is True, report
    assert list(report["roles"]) == ["consult", "context", "diet_plan", "exercise",
                                     "intake", "nutrition", "reminder", "report",
                                     "memory"]
    for role, item in report["roles"].items():
        assert item["ok"] is True, (role, item["problems"])
        assert item["action"] == "READ"
        assert item["budget"]["max_tokens"] > 0
        assert len(item["tools"]) >= 2


def test_budget_numbers_are_concrete():
    expected = {
        "consult": (6000, 2), "context": (8000, 1), "diet_plan": (20000, 2),
        "exercise": (6000, 2), "intake": (8000, 2), "nutrition": (5000, 1),
        "reminder": (3000, 1), "report": (6000, 1), "memory": (5000, 1),
    }
    for role, (tokens, calls) in expected.items():
        loaded = spec.load_spec(role)
        assert (loaded.budget.max_tokens, loaded.budget.max_calls) == (tokens, calls)


def test_spec_rejects_non_read_action(tmp_path):
    """权限动作越界必须被挡住（本组不允许把任何写动作挂到 Agent 身上）。"""
    path = spec.CONFIG_DIR / "consult.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["action"] = "WRITE"
    broken = tmp_path / "consult.json"
    broken.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    parsed = spec._parse("consult", json.loads(broken.read_text(encoding="utf-8")), broken)
    assert spec.validate_spec(parsed), "非 READ 动作必须报错"

    raw["action"] = "WRITE_CONFIRM"  # 矩阵外动作在解析阶段就该失败
    broken.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(spec.AgentSpecError):
        spec._parse("consult", json.loads(broken.read_text(encoding="utf-8")), broken)


# ------------------------------------------------------------------ intake

def test_intake_without_intent_produces_nothing(connector):
    from agent.team.roles.personal.adapters import intake

    out = intake.run({"message": "今天中午吃什么比较好"}, CTX)
    assert out["output"]["intent"] is None
    assert out["output"]["requires_confirmation"] is False
    assert out["output"]["write_performed"] is False
    assert connector.calls == []


def test_intake_proposal_stops_before_write(connector):
    from agent.team.roles.personal.adapters import intake

    out = intake.run({"message": "帮我记一下午餐吃了100克米饭"}, CTX)
    body = out["output"]
    assert body["intent"]["connector"] == "diet_add"
    assert body["requires_confirmation"] is True
    assert body["write_performed"] is False
    assert body["idempotency"]["client_token"]
    assert body["revision"]["required"] is False
    action = body["proposed_actions"][0]
    assert action["requires_user_confirm"] is True
    assert action["client_token"] == body["idempotency"]["client_token"]
    # 写连接器一次都没被调用
    assert not [name for name, _ in connector.calls if name in FakeConnector.WRITE_NAMES]


def test_intake_unknown_food_is_blocked(connector):
    from agent.team.roles.personal.adapters import intake

    out = intake.run({"message": "帮我记一下午餐吃了100克外星菜"}, CTX)
    body = out["output"]
    assert body["status"] == "blocked"
    assert body["requires_confirmation"] is False
    assert body["blocked"]


def test_intake_parse_phase_never_reads_memory(connector, memory_store, monkeypatch):
    """解析阶段不得注入记忆：记忆坏了也照样能识别"这餐吃了什么"。"""
    from agent.team.roles.personal.adapters import intake

    def must_not_read(*args, **kwargs):
        raise AssertionError("解析阶段不得读取长期记忆")

    monkeypatch.setattr(memory_store, "list", must_not_read)
    monkeypatch.setattr(memory_store, "active_for", must_not_read)

    out = intake.run({"message": "帮我记一下午餐吃了100克米饭"}, CTX)
    body = out["output"]
    assert body["intent"]["connector"] == "diet_add"
    assert body["write_performed"] is False
    assert any("解析阶段不读取长期记忆" in note for note in out["notes"])


# ----------------------------------------------------------------- context

def test_context_builds_envelope_and_manifest(connector, memory_store):
    from agent.team.roles.personal.adapters import context

    memory_store.add(SUBJECT, "目标：减脂", "goal")
    out = context.run({"question": "今天吃了什么"}, CTX)
    body = out["output"]
    assert body["status"] in ("complete", "partial")
    assert body["personal_data"]["pure_lookup"] is True
    assert body["context_envelope"]["subject_id"] == SUBJECT
    assert body["memories"], "热层记忆应被读出"
    assert isinstance(body["conflicts"], list)


def test_context_does_not_invent_missing_data(connector, memory_store, monkeypatch):
    from agent.team.roles.personal.adapters import context

    # 后端取数全部失败：必须如实记 missing，而不是给一份空数据当正常
    monkeypatch.setattr("agent.data_tools._connector_call",
                        lambda name, **kwargs: None)
    out = context.run({"question": "今天吃了什么"}, CTX)
    body = out["output"]
    assert body["status"] == "partial"
    assert body["degraded"] is True
    assert body["personal_data"]["failed"] == ["diet"]
    assert any(item["kind"] == "personal_data" and item["reason"] == "fetch_failed"
               for item in body["missing"])
    assert any(item["kind"] == "profile" for item in body["missing"])


# ----------------------------------------------------------------- nutrition

def test_nutrition_missing_is_not_zero():
    from agent.team.roles.personal.adapters import nutrition

    out = nutrition.run({"items": [{"calorie": 174, "protein": 3.2},
                                   {"protein": 1.0}],
                         "gender": "male", "age": 30}, CTX)
    body = out["output"]
    assert body["nutrient_sum"]["totals"]["calorie"] == 174.0
    assert body["nutrient_sum"]["coverage"]["protein"]["coverage"] == 1.0
    assert body["nutrient_sum"]["coverage"]["calorie"]["missing"] == 1
    assert body["rule"] == "missing_not_counted_as_zero"
    assert body["reference_check"] is None
    assert body["reference_scope"]["reason"] == "day_not_complete"


def test_nutrition_without_profile_does_not_guess_limits(monkeypatch):
    from agent.team.roles.personal.adapters import nutrition

    import agent.data_tools as data_tools
    monkeypatch.setattr(data_tools, "user_profile", lambda uid: None)
    out = nutrition.run({"items": [{"calorie": 500}], "keys": ["calorie"],
                         "scope": "day", "complete_day": True}, CTX)
    body = out["output"]
    assert body["reference_check"] is None
    assert any(item["kind"] == "reference_limits" for item in body["missing"])


# -------------------------------------------------------------------- report

def test_report_defaults_to_deterministic_facts(connector):
    from agent.team.roles.personal.adapters import report

    out = report.run({"days": 7}, CTX)
    body = out["output"]
    assert body["narrative_skipped"] is True
    assert body["report"] is None
    assert out["usage"] == {"tokens": 0, "calls": 0}
    assert body["coverage"]["statement"], "覆盖结论必须原样带上，不能自造"
    assert body["weekly_stats"]["period"]["window_days"] == 7


@pytest.mark.parametrize(("source", "key"), [
    ("diet_recent", "diet"),
    ("exercise_recent", "exercise"),
    ("body_trend", "body"),
])
def test_report_attributes_fetch_failure_to_the_source(connector, monkeypatch, source, key):
    from agent import data_tools
    from agent.team.roles.personal.adapters import report

    def timeout(*args, **kwargs):
        raise TimeoutError()

    monkeypatch.setattr(data_tools, source, timeout)
    body = report.run({"days": 7}, CTX)["output"]

    assert body["missing"] == [{"kind": "weekly_source", "key": key, "reason": "fetch_failed"}]
    assert body["status"] == "partial"
    if key == "diet":
        assert body["data_quality"] == "fetch_failed"
        assert body["coverage"]["recorded_days"] is None
    else:
        assert body["coverage"]["recorded_days"] == 7


def test_report_keeps_empty_diet_distinct_from_a_failed_fetch(connector):
    from agent.team.roles.personal.adapters import report

    connector.data["diet_recent"] = {"meals": [], "until": "2026-11-15"}
    out = report.run({"days": 7}, CTX)

    assert out["output"]["data_quality"] == "no_records"
    assert out["output"]["coverage"]["recorded_days"] == 0
    assert out["output"]["missing"] == []
    assert out["usage"] == {"tokens": 0, "calls": 0}


# -------------------------------------------------------------------- memory

def test_memory_is_read_only(connector, memory_store):
    from agent.team.roles.personal.adapters import memory

    memory_store.add(SUBJECT, "对花生过敏", "constraint")
    before = len(memory_store.list(SUBJECT, limit=100))
    out = memory.run({"question": "我的忌口", "text": "以后不吃香菜了"}, CTX)
    body = out["output"]
    after = len(memory_store.list(SUBJECT, limit=100))
    assert before == after, "读取与抽取不得改变记忆条数"
    assert body["write_performed"] is False
    assert body["memories"]
    assert "香菜" in body["revocations"]
    assert all(item["applied"] is False for item in body["candidates"])


# -------------------------------------------------------------------- consult

def test_consult_pure_lookup_is_deterministic(connector):
    from agent.team.roles.personal.adapters import consult

    out = consult.run({"question": "今天吃了什么"}, CTX)
    body = out["output"]
    assert body["answer_text"], "纯取数问句应由 data_tools.render_answer 直出"
    assert body["needs_model_answer"] is False
    assert body["non_diagnostic_notice"]
    assert out["usage"] == {"tokens": 0, "calls": 0}
    assert all(isinstance(cite["source_tier"], str) for cite in body["citations"])


# --------------------------------------------------------------- diet_plan

def _diet_plan_payload() -> dict:
    # 每次返回新对象：generate 会原地改写 daily_plan 里的食材名
    return {
        "goal": "减脂",
        "total_calories": 1800,
        "daily_plan": {
            "早餐": [{"food": "牛奶", "portion": "250毫升"},
                     {"food": "燕麦", "portion": "80克"}],
            "午餐": [{"food": "牛肉", "portion": "150克"},
                     {"food": "糙米", "portion": "100克"}],
            "晚餐": [{"food": "西兰花", "portion": "200克"}],
            "加餐": [{"food": "酸奶", "portion": "200克"}],
        },
        "tips": ["少油少盐"],
    }


def test_diet_plan_filters_allergens_and_restrictions(connector, monkeypatch):
    """只桩模型出口；过敏剔除与素食替换走既有 _validate_plan。"""
    from agent.diet_plan import DietPlanAgent
    from agent.team.roles.personal.adapters import diet_plan

    connector.data["user_profile"] = {
        **PROFILE, "allergies": "牛奶", "dietary_restrictions": "素食",
    }
    calls = []

    def fake_chat_json(messages, max_retries=2):
        calls.append(messages)
        return _diet_plan_payload()

    monkeypatch.setattr(DietPlanAgent, "chat_json", staticmethod(fake_chat_json))
    out = diet_plan.run({"goal": "减脂"}, CTX)
    body = out["output"]

    assert len(calls) == 1
    assert body["status"] == "complete"
    assert "牛奶" in body["avoided_foods"]
    assert any(item["from"] == "牛肉" and item["to"] == "豆腐"
               for item in body["replaced_foods"]), body["replaced_foods"]
    breakfast = [item["food"] for item in body["plan"]["daily_plan"]["早餐"]]
    assert "牛奶" not in breakfast and "燕麦" in breakfast
    assert body["disclaimer"]
    assert body["model_usage"] == {"tokens": 0, "calls": 1, "unattributed": True}
    assert out["usage"] == {"tokens": 0, "calls": 1}
    assert body["write_performed"] is False
    assert body["source"] == "agent.diet_plan.DietPlanAgent.generate"


def test_diet_plan_reads_java_allergic_foods_and_emits_candidates(
        connector, monkeypatch):
    """Java 档案字段是 ``allergic_foods``，生成层必须真的看得到。"""

    from agent.diet_plan import DietPlanAgent
    from agent.team.roles.personal.adapters import diet_plan

    connector.data["user_profile"] = {
        **PROFILE, "allergic_foods": "牛奶", "dietary_restrictions": "无",
    }
    monkeypatch.setattr(
        DietPlanAgent, "chat_json",
        staticmethod(lambda messages, max_retries=2: _diet_plan_payload()))

    body = diet_plan.run({"goal": "减脂"}, CTX)["output"]

    assert "牛奶" in body["avoided_foods"]
    foods = [item["food"] for meal in body["plan"]["daily_plan"].values()
             for item in meal]
    assert "牛奶" not in foods
    assert body["missing"] == []
    # 真实模型输出经协调器展示需要逐条 candidates；这里只验结构，不补营养数值。
    assert body["candidate_count"] == len(body["candidates"]) == len(foods)
    assert all("nutrients" not in item for item in body["candidates"])
    assert body["candidate_basis"] == "agent.diet_plan.DietPlanAgent.generate"


def test_diet_plan_names_each_missing_profile_field(connector, monkeypatch):
    from agent.diet_plan import DietPlanAgent
    from agent.team.roles.personal.adapters import diet_plan

    connector.data["user_profile"] = dict(PROFILE)
    monkeypatch.setattr(
        DietPlanAgent, "chat_json",
        staticmethod(lambda messages, max_retries=2: _diet_plan_payload()))

    body = diet_plan.run({"goal": "减脂"}, CTX)["output"]
    keys = {item["key"] for item in body["missing"]}
    assert keys == {"allergic_foods", "dietary_restrictions"}


def test_diet_plan_refuses_without_profile(connector, monkeypatch):
    from agent.diet_plan import DietPlanAgent
    from agent.team.roles.personal.adapters import diet_plan

    connector.data["user_profile"] = None

    def must_not_call(messages, max_retries=2):
        raise AssertionError("没有档案时不得调用模型生成配餐")

    monkeypatch.setattr(DietPlanAgent, "chat_json", staticmethod(must_not_call))
    with pytest.raises(ValueError):
        diet_plan.run({}, CTX)


# ----------------------------------------------------------------- exercise

def _exercise_payload() -> dict:
    return {
        "goal": "减脂",
        "weekly_schedule": [{"day": "周一", "exercise_type": "快走",
                             "duration": "30", "intensity": "中",
                             "description": "晚饭后快走"}],
        "precautions": ["模型给的提示：量力而行"],
    }


def test_exercise_adds_deterministic_precautions(connector, monkeypatch):
    """只桩模型出口；人群/慢病安全提示补齐与免责声明走既有实现。"""
    from agent.exercise_advice import ExerciseAdviceAgent
    from agent.team.roles.personal.adapters import exercise

    calls = []

    def fake_chat_json(messages, max_retries=2):
        calls.append(messages)
        return _exercise_payload()

    monkeypatch.setattr(ExerciseAdviceAgent, "chat_json",
                        staticmethod(fake_chat_json))
    out = exercise.run({"goal": "减脂", "chronic_diseases": "糖尿病"}, CTX)
    body = out["output"]

    assert len(calls) == 1
    assert body["status"] == "complete"
    assert body["weekly_schedule"]
    assert body["chronic_diseases"] == ["糖尿病"]
    joined = " ".join(body["precautions"])
    assert "模型给的提示" in joined            # 模型原有条目不删
    assert "监测血糖" in joined                # 慢病人群确定性补齐
    assert body["precautions"] == body["advice"]["precautions"]
    assert any(item["key"] == "bmi" for item in body["missing"]), body["missing"]
    assert body["model_usage"] == {"tokens": 0, "calls": 1, "unattributed": True}
    assert out["usage"] == {"tokens": 0, "calls": 1}
    assert body["write_performed"] is False
    assert body["source"] == "agent.exercise_advice.ExerciseAdviceAgent.advise"


def test_exercise_refuses_without_profile(connector, monkeypatch):
    from agent.exercise_advice import ExerciseAdviceAgent
    from agent.team.roles.personal.adapters import exercise

    connector.data["user_profile"] = None

    def must_not_call(messages, max_retries=2):
        raise AssertionError("没有档案时不得调用模型生成运动建议")

    monkeypatch.setattr(ExerciseAdviceAgent, "chat_json",
                        staticmethod(must_not_call))
    with pytest.raises(ValueError):
        exercise.run({}, CTX)


# ----------------------------------------------------------------- reminder

def test_reminder_reads_status_and_reports_blocked(proactive_env):
    from agent.team.roles.personal.adapters import reminder

    out = reminder.run({}, CTX)
    body = out["output"]

    assert body["status"] == "partial"
    assert body["subscription"]["subscribed"] is True
    assert body["subscription"]["channel"] == "email"
    assert body["due_state"]["due"] is True
    # 到期 ≠ 能发：订阅通道没接通必须单独说明，而不是混进"没到期"
    assert body["skip_reasons"] == ["channel_not_connected:email"]
    assert {item["capability"]: item["state"] for item in body["blocked"]} == {
        "out_of_app_delivery": "not_implemented",
        "weekly_in_app_dispatch": "other_process",
        "reminder_dispatch_trigger": "other_process",
    }
    assert body["channel_capability"]["in_app"]["connected"] is True
    assert body["channel_capability"]["email"]["connected"] is False
    assert body["notifications"] == []
    assert body["write_performed"] is False
    assert out["usage"] == {"tokens": 0, "calls": 0}


def test_reminder_whitelist_excludes_delivery_and_writes():
    """站外发送没有实现，就不许出现在工具白名单里。"""
    targets = spec.load_spec("reminder").tool_targets()
    assert "proactive.weekly_dispatch.due_state" in targets
    assert not [target for target in targets if target.endswith(".deliver")]
    assert not [target for target in targets
                if any(word in target for word in ("set_", "save_", "record_",
                                                   "mark_"))]


# ------------------------------------------------------- 分派 / 执行器契约

class _InlinePopen:
    """只桩进程边界：``Popen`` 就地执行组内 runner，其余仍是生产代码。"""

    def __init__(self, cmd, **kwargs):
        from agent.team.roles.personal import runner
        self.pid = os.getpid()
        self.returncode = runner.main([str(cmd[-1])])

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


@pytest.fixture
def dispatcher(tmp_path, connector, memory_store):
    from agent.team.access_gate import StaticRelationGateway
    from agent.team.roles.personal.group import build_personal_dispatcher
    from unittest.mock import patch

    with patch("services.generation_tasks.subprocess.Popen", _InlinePopen):
        built = build_personal_dispatcher(
            data_dir=str(tmp_path / "data"),
            relation_gateway=StaticRelationGateway(confirmed={(SUBJECT, SUBJECT)}),
            daily_token_limit=10_000_000,
            run_policy=ISOLATED,
        )
        built.service.poll_interval = 0
        yield built


def test_flow_runs_through_dispatcher(dispatcher):
    """适配器产物必须能被 dispatch + team_runner 原样消费。"""
    from agent.team.roles.personal.group import run_personal_flow

    report = run_personal_flow(
        dispatcher, actor_id=SUBJECT, subject_id=SUBJECT, intent="nutrition",
        inputs={"items": [{"calorie": 174, "protein": 3.2},
                          {"calorie": 100, "protein": 1.0}],
                "keys": ["calorie", "protein"], "gender": "male", "age": 30},
        flow_id="e2e-personal-nutrition",
    )
    assert report["status"] == "succeeded", report
    step = report["steps"][0]
    assert step["role_id"] == "nutrition"
    assert step["agent_status"] == "complete"
    assert step["tokens"] == 0 and step["calls"] == 0
    output = report["outputs"]["nutrition"]
    assert output["nutrient_sum"]["totals"]["protein"] == 4.2
    assert output["schema_version"] == "1.0"


def test_answer_flow_reads_then_answers(dispatcher):
    from agent.team.roles.personal.group import run_personal_flow

    report = run_personal_flow(
        dispatcher, actor_id=SUBJECT, subject_id=SUBJECT, intent="answer",
        inputs={"question": "今天吃了什么"}, flow_id="e2e-personal-answer",
    )
    assert report["status"] == "succeeded", report
    assert [step["role_id"] for step in report["steps"]] == ["context", "consult"]
    assert report["outputs"]["consult"]["answer_text"]
    assert report["outputs"]["context"]["context_envelope"]["subject_id"] == SUBJECT


def test_reminder_flow_is_consumable_by_dispatcher(dispatcher, proactive_env):
    """reminder 的 partial 产物同样必须能被 dispatch/runner 原样消费。"""
    from agent.team.roles.personal.group import run_personal_flow

    report = run_personal_flow(
        dispatcher, actor_id=SUBJECT, subject_id=SUBJECT, intent="reminder",
        inputs={}, flow_id="e2e-personal-reminder",
    )
    assert report["status"] == "succeeded", report
    step = report["steps"][0]
    assert step["role_id"] == "reminder"
    assert step["agent_status"] == "partial"
    output = report["outputs"]["reminder"]
    assert output["schema_version"] == "1.0"
    assert output["blocked"] and output["write_performed"] is False


def test_dispatcher_denies_other_subject(tmp_path, connector, memory_store):
    """越权读取他人数据必须在分派鉴权处被拒（不由适配器自行判断）。"""
    from agent.team.access_gate import StaticRelationGateway
    from agent.team.contracts import AccessAction, AccessDenied, BudgetLimits, TaskRequest
    from agent.team.roles.personal.group import build_personal_dispatcher
    from unittest.mock import patch

    with patch("services.generation_tasks.subprocess.Popen", _InlinePopen):
        built = build_personal_dispatcher(
            data_dir=str(tmp_path / "data2"),
            relation_gateway=StaticRelationGateway(confirmed={(SUBJECT, SUBJECT)}),
            daily_token_limit=10_000_000,
            run_policy=ISOLATED,
        )
        built.service.poll_interval = 0
        request = TaskRequest(
            actor_id=SUBJECT, subject_id=SUBJECT + 1, action=AccessAction.READ,
            task_type="team_chain_v1",
            payload={"role_id": "context",
                     "steps": [{"step_id": "context", "tokens": 1000,
                                "adapter": {"module": "agent.team.roles.personal.adapters.context",
                                            "entry": "run"},
                                "inputs": {"question": "今天吃了什么"}}]},
            limits=BudgetLimits(max_tokens=1000, max_calls=1),
            account_group="personal:blocked", client_token="blocked-1",
        )
        with pytest.raises(AccessDenied):
            built.submit(request)


# ------------------------------------------------------------- 删除性验证

def test_deletion_leaves_original_chain_intact():
    """删除性验证必须在**真子进程**里跑：先证明进程边界没被替身接管。

    2026-11-15 的审计跑出过 ``proc.stdout is None``：``returncode`` 是 0 却拿不到
    管道输出，``'DELETION_OK' in None`` 抛 TypeError。真实的
    ``subprocess.run(capture_output=True)`` 只会给 str，永远不会给 None —— 这个
    签名只可能来自"进程边界被替身/拦截器接管，子进程根本没起"。本模块别处又会把
    ``subprocess.Popen`` 换成同进程替身（``_InlinePopen``），所以这里必须先守住
    边界，再断言输出；否则失败信息会指向断言，掩盖"没执行"这个事实。
    """
    script = Path(__file__).resolve().parent / "verify_deletion.py"
    assert getattr(subprocess.Popen, "__module__", "") == "subprocess", (
        f"subprocess.Popen 被替换成 {subprocess.Popen!r}，"
        "删除性验证会变成同进程假跑；要修的是替身的作用域，不是断言"
    )
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(AI_SERVICE)
    proc = subprocess.run([sys.executable, str(script)],
                          cwd=str(AI_SERVICE),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=600, shell=False, env=env)
    assert isinstance(proc.stdout, str) and isinstance(proc.stderr, str), (
        f"管道输出没取到（stdout={proc.stdout!r}, stderr={proc.stderr!r}）："
        "这次没有真的执行子进程，先查进程边界/替身作用域"
    )
    assert proc.returncode == 0, (
        f"returncode={proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert "DELETION_OK" in proc.stdout, proc.stdout
    assert "probe_sha256:" in proc.stdout, proc.stdout


# ------------------------------------------------- 记忆 P2 第二批：周报边界

def _fixed_weekly_reader(start, end):
    """固定 7 天、每天一餐且四项营养完整的确定性数据源。"""
    from datetime import timedelta

    nutrients = ("calorie", "protein", "fat", "carb", "dietFiber",
                 "calcium", "dha", "folicAcid")

    def reader(tools, name, user_id, days, end_date):
        if name == "diet_recent":
            meals = [{
                "meal_id": f"m-{i}", "eat_date": (start + timedelta(days=i)).isoformat(),
                "meal_type": "午餐", "kcal": 500, "protein_g": 20,
                "fat_g": 10, "carb_g": 60,
                "coverage": {"items_total": 1, "items_known": 1,
                             "nutrients": {key: {"known": 1, "missing": 0}
                                           for key in nutrients}},
            } for i in range(7)]
            return {"since": start.isoformat(), "until": end.isoformat(),
                    "meals": meals,
                    "calculation": {"calc_version": "nutrition-v3",
                                    "rules_version": "rules-v2"}}, None
        if name == "exercise_recent":
            return {"since": start.isoformat(), "until": end.isoformat(),
                    "records": []}, None
        return {"since": start.isoformat(), "until": end.isoformat(),
                "series": []}, None

    return reader


def test_weekly_stats_regression_baseline_is_unchanged():
    """统计口径回归对比：固定数据源 → 硬编码基线（记忆注入不得改变）。"""
    from datetime import date

    from agent.weekly_stats import build_weekly_stats

    start, end = date(2026, 11, 15), date(2026, 11, 21)
    stats = build_weekly_stats(1, tools=object(), end_date=end,
                               source_reader=_fixed_weekly_reader(start, end))

    coverage = stats["week_coverage"]
    assert stats["data_quality"] == "complete"
    assert stats["data_sufficient"] is True
    assert coverage["recorded_days"] == coverage["window_days"] == 7
    assert coverage["coverage_ratio"] == 1.0
    assert coverage["scope"] == "full_window"
    assert coverage["statement"] == (
        "本周（2026-11-15 至 2026-11-21）7 天均有饮食记录，结论覆盖完整周期。")
    assert {key: item["known_days"] for key, item in coverage["nutrients"].items()} == {
        key: 7 for key in coverage["nutrients"]}
    diet_week = stats["diet_week"]
    assert diet_week["avg_per_recorded_day"]["calorie"] == 500.0
    assert diet_week["avg_per_recorded_day"]["protein"] == 20.0
    assert diet_week["avg_per_recorded_day"]["fat"] == 10.0
    assert diet_week["avg_per_recorded_day"]["carb"] == 60.0
    assert diet_week["totals_if_complete"]["calorie"] == 3500.0
    assert diet_week["totals_if_complete"]["protein"] == 140.0
    # 只有 meals 里带数值的营养素进入平均值；其余只有覆盖率、没有值。
    assert diet_week["avg_basis_days"] == {
        "calorie": 7, "protein": 7, "fat": 7, "carb": 7,
        "dietFiber": 0, "calcium": 0, "dha": 0, "folicAcid": 0}
    assert stats["calculation"]["calc_version"] == "nutrition-v3"


def test_report_memory_summary_only_confirmed_and_limited(connector, memory_store):
    from agent.team.roles.personal.adapters import report
    from agent.weekly_stats import build_weekly_stats

    memory_store.add(SUBJECT, "对花生过敏", "constraint")
    memory_store.add(SUBJECT, "正在减脂", "goal")
    memory_store.add(SUBJECT, "不吃香菜", "constraint", confirmation="pending")
    retired = memory_store.add(SUBJECT, "爱吃甜食", "goal")
    memory_store.retire(retired["id"])

    out = report.run({"days": 7, "memory_limit": 2}, CTX)["output"]
    summary = out["memory_summary"]

    assert summary["read_ok"] is True
    assert summary["confirmed_only"] is True
    assert summary["limit"] == 2
    assert summary["count"] == len(summary["items"]) == 2
    assert [item["kind"] for item in summary["items"]] == ["constraint", "goal"]
    contents = [item["content"] for item in summary["items"]]
    assert contents == ["对花生过敏", "正在减脂"]
    # 未确认与已退休记忆都不得进入摘要。
    assert "不吃香菜" not in contents and "爱吃甜食" not in contents
    # 统计口径不受记忆影响：与直接构建的结果完全一致。
    direct = build_weekly_stats(SUBJECT, days=7)
    assert out["weekly_stats"] == direct
    assert out["coverage"] == direct["week_coverage"]
    assert out["data_quality"] == direct["data_quality"]


def test_report_survives_memory_read_failure(connector, memory_store, monkeypatch):
    from agent.team.roles.personal.adapters import report

    def boom(*args, **kwargs):
        raise RuntimeError("memory store unavailable")

    monkeypatch.setattr(memory_store, "list", boom)
    out = report.run({"days": 7}, CTX)["output"]

    assert out["memory_summary"]["read_ok"] is False
    assert out["memory_summary"]["items"] == []
    assert out["memory_summary"]["error"].startswith("RuntimeError")
    assert out["weekly_stats"]["period"]["window_days"] == 7
    assert out["data_quality"] in ("partial", "complete", "no_records")


def test_weekly_report_prompt_memory_section_never_overrides_coverage(monkeypatch):
    from agent.weekly_report import WeeklyReportSummaryAgent

    captured = {}

    def fake_chat_json(messages, max_retries=2):
        captured["messages"] = messages
        return {"report_type": "weekly_health_report", "health_score": 80,
                "summary": "本周记录完整。", "highlights": [], "tips": [],
                "suggestions": []}

    monkeypatch.setattr(WeeklyReportSummaryAgent, "chat_json",
                        staticmethod(fake_chat_json))
    monkeypatch.setattr(WeeklyReportSummaryAgent, "get_kb_context",
                        staticmethod(lambda query, top_k=3: ""))

    core = ("calorie", "protein", "fat", "carb")
    complete = {
        "period": {"since": "2026-11-15", "until": "2026-11-21",
                   "window_days": 7},
        "week_coverage": {
            "window_days": 7, "recorded_days": 7, "scope": "full_window",
            "statement": "本周 7 天均有饮食记录，结论覆盖完整周期。",
            "nutrients": {key: {"coverage": 1} for key in core},
        },
        "diet_week": {"avg_per_recorded_day": {"calorie": 2000},
                      "avg_basis_days": {"calorie": 7}},
        "data_quality": "complete", "data_sufficient": True, "limitations": [],
    }
    memory = {"items": [
        {"kind": "constraint", "content": "对花生过敏"},
        {"kind": "goal", "content": "正在减脂"},
    ]}

    result = WeeklyReportSummaryAgent.generate(
        {"crowd_type": "普通成人"}, complete, memory_summary=memory)
    prompt = captured["messages"][1]["content"]

    assert "【长期目标与禁忌】" in prompt
    assert "对花生过敏" in prompt and "正在减脂" in prompt
    assert "本节优先级低于覆盖规则" in prompt
    assert "不得把未记录日当作 0" in prompt
    assert result["coverage"]["statement"] == (
        "本周 7 天均有饮食记录，结论覆盖完整周期。")

    # 覆盖不完整：即使有记忆也不调用模型，不产生整周结论。
    incomplete = dict(complete, week_coverage={
        "window_days": 7, "recorded_days": 3,
        "scope": "recorded_days_only",
        "statement": "本周 7 天中仅 3 天有饮食记录。",
        "nutrients": {key: {"coverage": 0.5} for key in core},
    })
    captured.clear()
    monkeypatch.setattr(
        WeeklyReportSummaryAgent, "chat_json",
        staticmethod(lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("覆盖不足时不得调用模型"))))
    deterministic = WeeklyReportSummaryAgent.generate(
        {"crowd_type": "普通成人"}, incomplete, memory_summary=memory)
    assert deterministic["coverage"]["statement"] == "本周 7 天中仅 3 天有饮食记录。"
    assert deterministic["health_score"] is None
    assert "messages" not in captured

    # 无记忆时不出现该节（向后兼容）。
    monkeypatch.setattr(WeeklyReportSummaryAgent, "chat_json",
                        staticmethod(fake_chat_json))
    captured.clear()
    deterministic_memory_free = WeeklyReportSummaryAgent.generate(
        {"crowd_type": "普通成人"}, complete, memory_summary=None)
    prompt_without_memory = captured["messages"][1]["content"]
    assert "【长期目标与禁忌】" not in prompt_without_memory
    assert deterministic_memory_free["coverage"]["statement"]
