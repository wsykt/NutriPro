# -*- coding: utf-8 -*-
"""第二阶段「饮食建议」验收（隔离库 + 替身执行器，无模型调用）。

覆盖验收 1~9 与第一阶段关键回归入口：

1  正常建议：候选 + 依据来源
2  档案缺失/不全：说明缺什么，不声称个性化
3  过敏/禁忌冲突：服务端规则拦下，给出具体冲突项
4  高风险：边界与就医建议，无处方/剂量
5  未采纳不产生任何记录写入
6  采纳后走既有记录链路（第一阶段行为不变）
7  取消无迟到写入；重启恢复已持久化任务与有效产物
8  跨账号读取/操作被拒
9  办公室气泡由服务端状态驱动（投影字段一致）
"""

from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from agent.team.personal_advice_coordinator import (
    DS_BLOCKED, DS_CANDIDATES, DS_CANDIDATES_PARTIAL, DS_NOT_APPLICABLE,
    DS_PROFILE_UNAVAILABLE, ERR_RUN_FORBIDDEN, ERR_RUN_NOT_FOUND,
    PersonalAdviceCoordinator, PersonalAdviceError,
)
from agent.team.personal_coordinator import (
    DS_WAITING_CONFIRM, PersonalDietCoordinator,
)
from agent.team.workflow_catalog import (
    PERSONAL_DIET_ADVICE_WORKFLOW_ID, PERSONAL_DIET_WORKFLOW_ID,
    WorkflowCatalog,
)
from agent.team.workflow_run_store import WorkflowRunStore

ACTOR = 101
SUBJECT = 101
OTHER = 202


class _Outcome:
    def __init__(self, role: str, output: dict, *, ok: bool = True) -> None:
        self.ok = ok
        self.task_id = f"task-{role}"
        self.status = "succeeded" if ok else "failed"
        self.attempt = 1
        self.error_code = None if ok else "ADAPTER_FAILED"
        self.error_message = None if ok else "替身执行器失败"
        self.replayed = False
        self.result = ({"result": {"steps": {role: {
            "output": output, "tokens": 0, "calls": 0, "status": "complete",
        }}}} if ok else {})


class FakeDispatcher:
    """不拉子进程、不碰模型：只回放任一输出，记录调用顺序。"""

    def __init__(self, outputs=None, failures=None) -> None:
        self.outputs = dict(outputs or {})
        self.failures = set(failures or ())
        self.calls = []

    def submit(self, request):
        role = request.payload["role_id"]
        self.calls.append({"role": role, "payload": request.payload,
                           "subject_id": request.subject_id})
        if role in self.failures:
            return _Outcome(role, {}, ok=False)
        return _Outcome(role, self.outputs.get(role, {}))


def _context_output(*, present=True, missing=None, facts=None) -> dict:
    return {
        "status": "complete" if present else "partial",
        "missing": list(missing or []),
        "issues": [],
        "publication_allowed": False,
        "scope": "profile_only",
        "profile_present": present,
        "profile": {"crowd_type": "普通人", "allergic_foods": "无",
                    "dietary_restrictions": "无"} if present else None,
        "subject_facts": facts,
        "used_purpose": "diet_advice_safety",
    }


def _candidate(cid: str, food: str, *, calorie: float, protein: float = 0,
               fat: float = 0, carb: float = 0) -> dict:
    return {
        "candidate_id": cid, "meal": "午餐", "food": food,
        "portion": "100克", "weight_g": 100,
        "nutrients": {"calorie": calorie, "protein": protein,
                      "fat": fat, "carb": carb},
        "basis": "server_stub_fixture_per_portion_v1",
    }


def _plan_output(*, extra=None, self_report=None) -> dict:
    candidates = [
        _candidate("c1", "糙米饭", calorie=174, protein=3.9, fat=1.2, carb=36),
        _candidate("c2", "清蒸鸡胸肉", calorie=159.6, protein=26.6,
                   fat=5.8, carb=0),
        _candidate("c3", "西兰花", calorie=51, protein=4.2, fat=0.6, carb=10.2),
    ]
    candidates.extend(extra or [])
    return {
        "status": "complete", "missing": [], "issues": [],
        "publication_allowed": False,
        "goal": "减脂",
        "candidates": candidates,
        "candidate_count": len(candidates),
        "candidate_basis": "server_stub_fixture_per_portion_v1",
        "source": "model_stub:deterministic_v1",
        "model_usage": {"tokens": 0, "calls": 0,
                        "unattributed": False, "stub": True},
        "self_reported_safety": self_report,
        "write_performed": False,
    }


PROFILE_OK = {"crowd_type": "普通人", "allergic_foods": "无",
              "dietary_restrictions": "无", "taste_preference": "清淡"}


def _build(tmp_path, *, profile=PROFILE_OK, outputs=None, failures=None,
           db_name="advice.db", reader=None, gateway=None):
    store = WorkflowRunStore(db_path=str(tmp_path / db_name))
    dispatcher = FakeDispatcher(
        outputs=outputs or {"context": _context_output(),
                            "diet_plan": _plan_output()},
        failures=failures)
    coordinator = PersonalAdviceCoordinator(
        store=store,
        catalog=WorkflowCatalog.isolated([PERSONAL_DIET_ADVICE_WORKFLOW_ID]),
        dispatcher_factory=lambda: dispatcher,
        profile_reader=reader or (lambda subject: profile),
        gateway=gateway,
    )
    return coordinator, dispatcher, store


# ---------------- 1. 正常建议 ----------------

def test_normal_advice_produces_candidates_with_evidence(tmp_path):
    coordinator, dispatcher, _ = _build(tmp_path)
    view = coordinator.submit(message="给我一份减脂午餐建议", goal="减脂",
                              actor_id=ACTOR, subject_id=SUBJECT)

    assert view["status"] == "succeeded"
    assert view["display_state"] == DS_CANDIDATES
    assert [call["role"] for call in dispatcher.calls] == ["context", "diet_plan"]
    assert len(view["candidates"]) == 3
    assert all(item["blocked"] is False for item in view["candidates"])
    assert view["safety"]["verdict"] == "pass"
    assert view["safety"]["personalized"] is True
    assert view["safety"]["nutrition"]["totals"]["calorie"] == pytest.approx(384.6)
    assert view["safety"]["nutrition"]["calculated_by"].endswith("sum_nutrients_with_coverage")
    assert view["evidence"]["profile"]["read_ok"] is True
    assert view["evidence"]["candidates"]["source"] == "model_stub:deterministic_v1"
    assert view["layers"] == {
        "candidate_generated": True, "user_adopted": False,
        "record_written": False, "validated": False,
        "note": "候选生成≠用户采纳≠写入记录≠判定有效；采纳后走既有记录链",
    }
    # 气泡只来自服务端状态
    assert view["agent_states"]["chief"]["state"] == "done"
    assert view["agent_states"]["personal.context"]["state"] == "done"
    assert view["agent_states"]["personal.diet_plan"]["state"] == "done"


# ---------------- 2. 档案缺失 / 不全 ----------------

def test_profile_unavailable_reports_limits_not_personalized(tmp_path):
    coordinator, _, _ = _build(
        tmp_path, reader=lambda subject: None,
        outputs={"context": _context_output(present=False), "diet_plan": _plan_output()})
    view = coordinator.submit(message="给我一份午餐建议",
                              actor_id=ACTOR, subject_id=SUBJECT)

    assert view["status"] == "partial"
    assert view["display_state"] == DS_PROFILE_UNAVAILABLE
    assert view["safety"]["checked"] is False
    assert view["safety"]["verdict"] == "unavailable"
    assert view["safety"]["personalized"] is False
    assert any("不能声称" in note or "通用参考" in note
               for note in view["limitations"])
    assert view["profile"]["present"] is False
    assert view["candidates"], "候选可以给，但必须标注为通用参考"


def test_profile_fields_empty_is_unverified_not_no_allergy(tmp_path):
    profile = {"crowd_type": "", "allergic_foods": "",
               "dietary_restrictions": ""}
    coordinator, _, _ = _build(tmp_path, profile=profile)
    view = coordinator.submit(message="晚餐吃什么", actor_id=ACTOR,
                              subject_id=SUBJECT)

    assert view["status"] == "partial"
    assert view["display_state"] == DS_CANDIDATES_PARTIAL
    assert view["safety"]["verdict"] == "unverified"
    assert view["safety"]["personalized"] is False
    missing_keys = {item["key"] for item in view["safety"]["missing_fields"]}
    assert missing_keys == {"allergic_foods", "dietary_restrictions", "crowd_type"}
    reasons = {item["reason"] for item in view["safety"]["unverified_reasons"]}
    assert reasons == {"empty_in_profile"}
    assert any("不等于没有" in note for note in view["notes"])


# ---------------- 3. 过敏 / 禁忌冲突 ----------------

def test_allergy_conflict_blocked_and_self_report_ignored(tmp_path):
    profile = {"crowd_type": "普通人", "allergic_foods": "花生",
               "dietary_restrictions": "无"}
    plan = _plan_output(
        extra=[_candidate("c9", "花生酱吐司", calorie=300)],
        self_report={"allergen_free": True, "safe": True,
                     "note": "模型自述：不含过敏原"},
    )
    coordinator, _, _ = _build(
        tmp_path, profile=profile,
        outputs={"context": _context_output(), "diet_plan": plan})
    view = coordinator.submit(message="早餐推荐", actor_id=ACTOR,
                              subject_id=SUBJECT)

    assert view["status"] == "blocked"
    assert view["display_state"] == DS_BLOCKED
    assert view["safety"]["verdict"] == "conflict"
    assert view["safety"]["blocked"] is True
    assert len(view["safety"]["conflicts"]) == 1
    conflict = view["safety"]["conflicts"][0]
    assert conflict["candidate_id"] == "c9"
    assert conflict["kind"] == "allergy"
    assert conflict["ingredient"] == "花生"
    assert conflict["source"] == "profile"
    # 不自动替换：冲突候选仍在，只是被标记
    blocked = [item for item in view["candidates"] if item["blocked"]]
    assert blocked and blocked[0]["food"] == "花生酱吐司"
    assert len(view["candidates"]) == 4
    # 模型自述没有被采信
    assert view["safety"]["verdict"] != "pass"


def test_dietary_restriction_conflict_is_reported(tmp_path):
    profile = {"crowd_type": "普通人", "allergic_foods": "无",
               "dietary_restrictions": "素食"}
    plan = _plan_output(extra=[_candidate("c9", "红烧牛肉", calorie=260)])
    coordinator, _, _ = _build(
        tmp_path, profile=profile,
        outputs={"context": _context_output(), "diet_plan": plan})
    view = coordinator.submit(message="午餐建议", actor_id=ACTOR,
                              subject_id=SUBJECT)

    assert view["status"] == "blocked"
    conflict = view["safety"]["conflicts"][0]
    assert conflict["kind"] == "restriction"
    assert conflict["constraint"] == "素食"
    assert conflict["ingredient"] in ("牛肉", "红烧牛肉")


# ---------------- 4. 高风险 ----------------

def test_high_risk_returns_boundaries_and_no_prescription(tmp_path):
    profile = {"crowd_type": "糖尿病", "allergic_foods": "无",
               "dietary_restrictions": "无"}
    coordinator, _, _ = _build(tmp_path, profile=profile)
    view = coordinator.submit(message="推荐一份控糖午餐", actor_id=ACTOR,
                              subject_id=SUBJECT)

    assert view["status"] == "partial"
    assert view["display_state"] == DS_CANDIDATES_PARTIAL
    high = view["high_risk"]
    assert high["level"] == "high"
    assert high["boundaries"] and high["seek_care"]
    assert high["prescription_generated"] is False
    assert high["medication_dosage"] is None
    assert view["safety"]["professional_signoff"]["required"] is True
    assert view["safety"]["professional_signoff"]["status"] == "not_signed"
    assert view["safety"]["professional_signoff"]["signed_by"] is None
    assert any("未生成处方" in note for note in view["notes"])


# ---------------- 5. 未采纳零写入 ----------------

def test_candidate_generation_writes_nothing(tmp_path, monkeypatch):
    health_db = tmp_path / "health.db"
    conn = sqlite3.connect(health_db)
    conn.execute("CREATE TABLE diet_meal (id INTEGER PRIMARY KEY, title TEXT)")
    conn.execute("INSERT INTO diet_meal (title) VALUES ('既有餐次')")
    conn.commit()
    conn.close()
    before = hashlib.sha256(health_db.read_bytes()).hexdigest()

    import connectors

    def _forbidden(*args, **kwargs):
        raise AssertionError("建议链不得调用任何写连接器")

    monkeypatch.setattr(connectors, "call", _forbidden)

    coordinator, _, store = _build(tmp_path)
    view = coordinator.submit(message="午餐建议", actor_id=ACTOR,
                              subject_id=SUBJECT)

    assert view["layers"]["record_written"] is False
    assert view["layers"]["user_adopted"] is False
    assert [step["role_id"] for step in view["steps"]] == [
        "personal.context", "personal.diet_plan"]
    assert hashlib.sha256(health_db.read_bytes()).hexdigest() == before
    assert store.latest_for(ACTOR, SUBJECT, PERSONAL_DIET_WORKFLOW_ID) is None


# ---------------- 6. 采纳走既有记录链路 ----------------

def _proposal() -> dict:
    return {
        "status": "complete", "evidence_refs": [], "missing": [], "issues": [],
        "proposed_actions": [{
            "action": "diet_add", "kind": "write_proposal",
            "params": {"meal_type": "lunch", "client_token": "tok-record"},
            "items": [{"food_name": "米饭", "food_id": 11, "eat_weight": 150,
                       "match": "exact", "match_label": "完全匹配"}],
            "requires_user_confirm": True, "client_token": "tok-record",
        }],
        "publication_allowed": False,
        "intent": {"connector": "diet_add", "summary": "记录午餐",
                   "params": {"meal_type": "lunch", "client_token": "tok-record"}},
        "blocked": [], "requires_confirmation": True,
        "requires_selection": False, "requires_quantity_review": False,
        "quantity_review": [], "write_performed": False,
    }


def _snapshot(meal_id: int = 321) -> dict:
    return {
        "meal_id": meal_id, "eat_date": "2026-11-22", "meal_type": "lunch",
        "revision": 1, "snapshot_digest": "digest-advice",
        "items": [{"item_id": 1, "food_id": 11, "food_name": "米饭",
                   "eat_weight_g": 150, "status": "ok"}],
        "nutrition": {"totals": {"calorie": 174.0}, "coverage": {
            "complete": True, "items_total": 1, "items_counted": 1,
            "items_unresolved": 0, "nutrients": {}, "limitations": []},
            "calculation": {"scope": "meal"}},
    }


def _nutrition_output() -> dict:
    return {
        "status": "complete", "missing": [], "issues": [],
        "headline": {"calorie": 174.0},
        "nutrient_sum": {"totals": {"calorie": 174.0}, "complete": True,
                         "rule": "snapshot_authoritative"},
        "scope": "meal", "rule": "snapshot_authoritative_missing_not_zero",
        "snapshot_ref": {"meal_id": 321, "revision": 1},
        "reference_scope": {"daily_comparison_performed": False},
    }


def test_adoption_uses_existing_record_chain(tmp_path):
    advice, _, store = _build(tmp_path, db_name="shared.db")
    advice_view = advice.submit(message="午餐建议", actor_id=ACTOR,
                                subject_id=SUBJECT)
    assert advice_view["status"] == "succeeded"

    record_dispatcher = FakeDispatcher(
        outputs={"intake": _proposal(), "nutrition": _nutrition_output()})
    record = PersonalDietCoordinator(
        store=WorkflowRunStore(db_path=str(tmp_path / "shared.db")),
        catalog=WorkflowCatalog.isolated([PERSONAL_DIET_WORKFLOW_ID]),
        dispatcher_factory=lambda: record_dispatcher,
        snapshot_reader=lambda subject, actor, meal: _snapshot(meal),
    )
    pending = record.submit(message="午餐吃了米饭", actor_id=ACTOR,
                            subject_id=SUBJECT)
    assert pending["status"] == "waiting_user"
    assert pending["display_state"] == DS_WAITING_CONFIRM

    saved = record.confirm_meal(run_id=pending["run_id"], actor_id=ACTOR,
                                subject_id=SUBJECT, meal_id=321)
    assert saved["status"] == "succeeded"

    # 建议任务不被采纳/写入反向污染
    replayed = advice.get(run_id=advice_view["run_id"], actor_id=ACTOR,
                          subject_id=SUBJECT)
    assert replayed["status"] == "succeeded"
    assert replayed["layers"]["record_written"] is False


# ---------------- 7. 取消 / 重启恢复 ----------------

def _create_running_run(store, coordinator, message="午餐建议", *,
                        actor=ACTOR, subject=SUBJECT):
    import uuid
    run_id = uuid.uuid4().hex
    plan = coordinator._plan(message, "")
    store.create({
        "run_id": run_id, "workflow_id": PERSONAL_DIET_ADVICE_WORKFLOW_ID,
        "entry": "user", "actor_id": actor, "subject_id": subject,
        "status": "running", "display_state": "advice_processing",
        "stage": "intent",
        "plan_json": json.dumps(plan, ensure_ascii=False, sort_keys=True),
        "plan_digest": "digest", "client_token": run_id,
    })
    return run_id


def test_cancel_prevents_late_dispatch_and_recover_replays(tmp_path):
    coordinator, dispatcher, store = _build(tmp_path)
    run_id = _create_running_run(store, coordinator)

    cancelled = coordinator.cancel(run_id=run_id, actor_id=ACTOR,
                                   subject_id=SUBJECT)
    assert cancelled["status"] == "cancelled"
    assert dispatcher.calls == []
    assert coordinator.recover(run_id=run_id, actor_id=ACTOR,
                               subject_id=SUBJECT)["status"] == "cancelled"
    assert dispatcher.calls == []


def test_restart_recovers_persisted_artifacts(tmp_path):
    coordinator, dispatcher, store = _build(tmp_path)
    run_id = _create_running_run(store, coordinator)
    store.upsert_step(run_id, 0, "context", role_id="personal.context",
                      status="completed", state="completed",
                      output_json=_context_output(), artifact_valid=True,
                      attempt=1)

    restarted_dispatcher = FakeDispatcher(
        outputs={"diet_plan": _plan_output()})
    restarted = PersonalAdviceCoordinator(
        store=WorkflowRunStore(db_path=str(tmp_path / "advice.db")),
        catalog=WorkflowCatalog.isolated([PERSONAL_DIET_ADVICE_WORKFLOW_ID]),
        dispatcher_factory=lambda: restarted_dispatcher,
        profile_reader=lambda subject: PROFILE_OK,
    )
    view = restarted.recover(run_id=run_id, actor_id=ACTOR, subject_id=SUBJECT)

    assert view["status"] == "succeeded"
    assert view["recovery"]["reused"] == ["context"]
    assert view["recovery"]["rerun"] == ["diet_plan"]
    assert [call["role"] for call in restarted_dispatcher.calls] == ["diet_plan"]

    # 已完成的 run 再重启：有效产物直接复用，不再派发角色
    replay_dispatcher = FakeDispatcher(failures={"context", "diet_plan"})
    replay = PersonalAdviceCoordinator(
        store=WorkflowRunStore(db_path=str(tmp_path / "advice.db")),
        catalog=WorkflowCatalog.isolated([PERSONAL_DIET_ADVICE_WORKFLOW_ID]),
        dispatcher_factory=lambda: replay_dispatcher,
        profile_reader=lambda subject: PROFILE_OK,
    ).recover(run_id=run_id, actor_id=ACTOR, subject_id=SUBJECT)
    assert replay["status"] == "succeeded"
    assert replay["recovery"]["reused"] == ["context", "diet_plan"]
    assert replay_dispatcher.calls == []


# ---------------- 8. 跨账号 ----------------

def test_cross_account_read_and_operate_rejected(tmp_path):
    coordinator, _, _ = _build(tmp_path)
    view = coordinator.submit(message="午餐建议", actor_id=ACTOR,
                              subject_id=SUBJECT)

    with pytest.raises(PersonalAdviceError) as read_error:
        coordinator.get(run_id=view["run_id"], actor_id=OTHER, subject_id=OTHER)
    assert read_error.value.code == ERR_RUN_FORBIDDEN

    with pytest.raises(PersonalAdviceError) as cancel_error:
        coordinator.cancel(run_id=view["run_id"], actor_id=OTHER,
                           subject_id=OTHER)
    assert cancel_error.value.code == ERR_RUN_FORBIDDEN

    with pytest.raises(PersonalAdviceError) as missing_error:
        coordinator.get(run_id="does-not-exist", actor_id=ACTOR,
                        subject_id=SUBJECT)
    assert missing_error.value.code == ERR_RUN_NOT_FOUND


# ---------------- 9. 非建议请求不派发角色 ----------------

def test_non_advice_request_skips_all_roles(tmp_path):
    coordinator, dispatcher, _ = _build(tmp_path)
    view = coordinator.submit(message="你好", actor_id=ACTOR,
                              subject_id=SUBJECT)

    assert view["status"] == "blocked"
    assert view["display_state"] == DS_NOT_APPLICABLE
    assert dispatcher.calls == []
    assert view["candidates"] == []
    assert view["layers"]["candidate_generated"] is False
    assert view["agent_states"]["personal.context"]["state"] == "not_participated"


# ---------------- 10. 模型替身 ----------------

def test_diet_plan_stub_uses_zero_model_calls():
    from agent.team.roles.personal.adapters import diet_plan

    result = diet_plan.run({"model_stub": True, "goal": "减脂",
                            "usage": "diet_advice"},
                           {"subject_id": SUBJECT})

    assert result["usage"] == {"tokens": 0, "calls": 0}
    assert result["output"]["source"] == "model_stub:deterministic_v1"
    assert result["output"]["write_performed"] is False
    assert result["output"]["self_reported_safety"] is None
    assert len(result["output"]["candidates"]) == 9


# ---------------- 11. 步骤上下文（失败步骤也能读） ----------------

def test_step_context_projects_inputs_and_output(tmp_path):
    coordinator, _, _ = _build(tmp_path)
    view = coordinator.submit(message="午餐想吃清淡一点", goal="均衡饮食",
                              actor_id=ACTOR, subject_id=SUBJECT)

    context = coordinator.step_context(
        run_id=view["run_id"], step_id="context",
        actor_id=ACTOR, subject_id=SUBJECT)
    assert context["status"] == "completed"
    assert context["inputs"]["question"] == "午餐想吃清淡一点"
    assert context["inputs"]["scope"] == "profile_only"
    assert context["output"]["profile_present"] is True

    plan = coordinator.step_context(
        run_id=view["run_id"], step_id="diet_plan",
        actor_id=ACTOR, subject_id=SUBJECT)
    assert plan["status"] == "completed"
    assert plan["inputs"]["goal"] == "均衡饮食"
    assert plan["output"]["candidate_count"] == 3
    assert plan["output"]["source"] == "model_stub:deterministic_v1"


# ---------------- 12. 无可计算营养时不谎报完整 ----------------

def test_nutrition_not_complete_when_candidates_have_no_nutrients(tmp_path):
    plan = _plan_output()
    for item in plan["candidates"]:
        item.pop("nutrients", None)
    coordinator, _, _ = _build(
        tmp_path,
        outputs={"context": _context_output(), "diet_plan": plan})
    view = coordinator.submit(message="午餐建议", actor_id=ACTOR,
                              subject_id=SUBJECT)

    nutrition = view["safety"]["nutrition"]
    assert nutrition["totals"] == {}
    assert nutrition["complete"] is False
    assert nutrition["computable_items"] == 0


# ---------------- 13. 记忆 P2：事实交接与来源一致性 ----------------

def _isolated_memory(tmp_path, monkeypatch, contents):
    from memory import store as mstore
    from memory.store import KIND_CONSTRAINT, MemoryStore

    mem = MemoryStore(db_path=str(tmp_path / "memory.db"))
    records = []
    for content in contents:
        records.append(mem.add(str(SUBJECT), content, KIND_CONSTRAINT))
    monkeypatch.setattr(mstore, "memory_store", mem)
    return mem, records


def test_subject_facts_field_whitelist_by_purpose(tmp_path, monkeypatch):
    from memory import store as mstore
    from memory.store import MemoryStore
    from services.subject_facts import SubjectFactError, load_subject_facts

    monkeypatch.setattr(mstore, "memory_store",
                        MemoryStore(db_path=str(tmp_path / "memory.db")))
    profile = {"allergic_foods": "花生", "height_cm": 170,
               "dietary_restrictions": "无"}
    facts = load_subject_facts(SUBJECT, "diet_advice",
                               profile_reader=lambda subject: profile)

    # 白名单之外（身高）不返回；白名单内字段照画。
    assert "height_cm" not in facts["profile"]
    assert facts["profile"]["allergic_foods"] == "花生"
    assert facts["fields"]["dietary_restrictions"]["state"] == "declared_none"
    with pytest.raises(SubjectFactError):
        load_subject_facts(SUBJECT, "unregistered_purpose",
                           profile_reader=lambda subject: profile)


def test_context_subject_facts_reach_diet_plan_without_profile_digest(tmp_path):
    from services.subject_facts import load_subject_facts

    facts = load_subject_facts(SUBJECT, "diet_advice",
                               profile_reader=lambda subject: PROFILE_OK)
    coordinator, dispatcher, _ = _build(
        tmp_path,
        outputs={"context": _context_output(facts=facts),
                 "diet_plan": _plan_output()})

    view = coordinator.submit(message="午餐建议", actor_id=ACTOR,
                              subject_id=SUBJECT)

    plan_call = next(call for call in dispatcher.calls
                     if call["role"] == "diet_plan")
    inputs = plan_call["payload"]["steps"][0]["inputs"]
    assert inputs["subject_facts"]["purpose"] == "diet_advice"
    assert inputs["subject_facts"]["profile"]["allergic_foods"] == "无"
    assert "profile_digest" not in inputs
    # 步骤上下文也能看到真正传下去的事实（而不是只能看到指纹）。
    projected = coordinator.step_context(
        run_id=view["run_id"], step_id="diet_plan",
        actor_id=ACTOR, subject_id=SUBJECT)
    assert projected["inputs"]["subject_facts"]["purpose"] == "diet_advice"


def test_memory_allergy_blocks_and_profile_allergy_still_blocks(tmp_path, monkeypatch):
    mem, records = _isolated_memory(tmp_path, monkeypatch, ["对花生过敏"])
    profile = {"crowd_type": "普通人", "allergic_foods": "牛奶",
               "dietary_restrictions": "无"}
    plan = _plan_output(extra=[
        _candidate("c9", "花生酱吐司", calorie=300),
        _candidate("c10", "牛奶", calorie=135),
    ])
    coordinator, _, _ = _build(
        tmp_path, profile=profile,
        outputs={"context": _context_output(), "diet_plan": plan})

    view = coordinator.submit(message="早餐推荐", actor_id=ACTOR,
                              subject_id=SUBJECT)

    assert view["status"] == "blocked"
    sources = {}
    for conflict in view["safety"]["conflicts"]:
        sources.setdefault(conflict["candidate_id"], set()).add(conflict["source"])
    # 记忆里的"对花生过敏"拦住花生候选；档案里的"牛奶"照样拦住牛奶候选。
    assert sources["c9"] == {"memory"}
    assert sources["c10"] == {"profile"}
    counts = view["safety"]["constraint_evidence"]["counts"]
    assert counts["memory"] >= 1 and counts["profile"] >= 1

    # 候选侧也要标出依据来自档案还是记忆。
    candidates = {item["candidate_id"]: item for item in view["candidates"]}
    assert candidates["c9"]["safety_basis"][0]["source"] == "memory"
    assert candidates["c10"]["safety_basis"][0]["source"] == "profile"

    # 删掉那条记忆：只解除记忆这一个来源，档案来源仍生效。
    assert mem.delete(records[0]["id"], user_id=str(SUBJECT))
    view2 = coordinator.submit(message="早餐推荐", actor_id=ACTOR,
                               subject_id=SUBJECT, client_token="after-delete")

    sources2 = {}
    for conflict in view2["safety"]["conflicts"]:
        sources2.setdefault(conflict["candidate_id"], set()).add(conflict["source"])
    assert "c9" not in sources2, "记忆删除后花生不再被拦"
    assert sources2["c10"] == {"profile"}, "档案来源不因记忆删除而失效"
    assert view2["safety"]["verdict"] == "conflict"


def test_revoked_delegation_old_run_never_reads_new_subject_memory(tmp_path, monkeypatch):
    from memory import store as mstore
    from memory.store import KIND_CONSTRAINT, MemoryStore

    caregiver, ward = 101, 202
    mem = MemoryStore(db_path=str(tmp_path / "memory.db"))
    mem.add(str(ward), "对花生过敏", KIND_CONSTRAINT)
    monkeypatch.setattr(mstore, "memory_store", mem)

    calls = []
    original_list = mem.list

    def _spy(user_id, *args, **kwargs):
        calls.append(str(user_id))
        return original_list(user_id, *args, **kwargs)

    monkeypatch.setattr(mem, "list", _spy)

    coordinator, _, store = _build(
        tmp_path, profile=PROFILE_OK,
        reader=lambda subject: dict(PROFILE_OK, subject=subject))
    # 代管关系有效时创建旧 run：actor=代管人，subject=被监护人。
    run_id = _create_running_run(store, coordinator,
                                 actor=caregiver, subject=ward)

    # 模拟撤权后：调用方回到自己的 subject，旧 run 必须在读任何事实前被拒。
    calls.clear()
    with pytest.raises(PersonalAdviceError) as exc:
        coordinator.recover(run_id=run_id, actor_id=caregiver,
                            subject_id=caregiver)
    assert exc.value.code == ERR_RUN_FORBIDDEN
    assert calls == [], "撤权后的旧 run 不得读取新 subject 的记忆"

    # 授权仍有效时，旧 run 只读它绑定的 subject（被监护人），不读代管人自己。
    view = coordinator.recover(run_id=run_id, actor_id=caregiver,
                               subject_id=ward)
    assert view["status"] in ("succeeded", "partial", "blocked")
    assert calls and set(calls) == {str(ward)}


def test_delegated_advice_read_submit_adopt_and_revoke(tmp_path, monkeypatch):
    """代管建议：读取/提交/采纳都走 actor=监护人、subject=被监护人。

    Python 协调器已支持该组合；桌面是否开放代管入口由 Java 授权决定
    （当前未接，见验收记录）。这里钉住候选归属与撤权语义。
    """
    from agent.team.access_gate import StaticRelationGateway
    from memory import store as mstore
    from memory.store import MemoryStore
    from memory.task_feedback import ERR_ACCESS_DENIED

    caregiver, ward = ACTOR, OTHER
    mem = MemoryStore(db_path=str(tmp_path / "memory-deleg.db"))
    monkeypatch.setattr(mstore, "memory_store", mem)
    gateway = StaticRelationGateway(confirmed={(caregiver, ward)})
    coordinator, _, _ = _build(tmp_path, gateway=gateway)

    view = coordinator.submit(message="给我一份午餐建议",
                              actor_id=caregiver, subject_id=ward)
    assert view["status"] == "succeeded"
    assert int(view["subject_id"]) == ward

    # 读取：带同一 actor/subject 组合可读回。
    fetched = coordinator.get(run_id=view["run_id"], actor_id=caregiver,
                              subject_id=ward)
    assert fetched["run_id"] == view["run_id"]

    adopted = coordinator.adopt(run_id=view["run_id"], actor_id=caregiver,
                                subject_id=ward, text="我以后不吃香菜")
    assert adopted["adopted"] is True
    cand = mem.list_candidates(ward)[0]
    assert cand["user_id"] == str(ward), "候选归主体，不归操作人"
    assert cand["origin_actor_id"] == caregiver
    assert mem.list_candidates(caregiver) == []

    # 撤权后同一入口立即拒绝，且不新增候选。
    gateway.confirmed.clear()
    gateway.revoked.add((caregiver, ward))
    with pytest.raises(PersonalAdviceError) as exc:
        coordinator.adopt(run_id=view["run_id"], actor_id=caregiver,
                          subject_id=ward, text="我不吃葱")
    assert exc.value.code == ERR_ACCESS_DENIED
    assert len(mem.list_candidates(ward)) == 1

