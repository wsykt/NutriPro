# -*- coding: utf-8 -*-
"""饮食多 Agent 链路验收（隔离库 + 替身执行器，无模型调用）。

覆盖 docs/181 本轮验收 1~10：

1  正常记录一餐并得到营养结果
2  生熟/变体不明确，等待选择
3  数量不明确，等待补充
4  未确认不能保存（不会派发营养步骤）
5  重复确认只产生一餐（营养只跑一次）
6  保存成功后读取失败，恢复不重复保存
7  跨账号读取或操作被拒
8  取消后没有迟到写入
9  重启后能恢复已持久化的任务与有效产物
10 办公室气泡、步骤与实际后台状态一致
"""

from __future__ import annotations

import pytest

from agent.team.personal_coordinator import (
    DS_NUTRITION_READY, DS_SAVED_PENDING_NUTRITION, DS_WAITING_CONFIRM,
    ERR_RUN_CANCELLED, ERR_RUN_FORBIDDEN, PersonalDietCoordinator,
    PersonalDietError, SnapshotReadError,
)
from agent.team.workflow_catalog import (
    PERSONAL_DIET_WORKFLOW_ID, WorkflowCatalog,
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


def _proposal(*, items=None, requires_confirmation=True,
              requires_selection=False, missing=None, connector="diet_add",
              quantity_review=None) -> dict:
    items = items if items is not None else [
        {"food_name": "米饭", "food_id": 11, "eat_weight": 150,
         "match": "exact", "match_label": "完全匹配"},
        {"food_name": "煎蛋", "food_id": 22, "eat_weight": 55,
         "match": "exact", "match_label": "完全匹配"},
    ]
    return {
        "status": "partial" if requires_selection else "complete",
        "evidence_refs": [],
        "missing": list(missing or ([] if not requires_selection else [
            {"kind": "food_choice", "item": 0, "reason": "variant_not_selected"}])),
        "issues": [],
        "proposed_actions": [{
            "action": connector, "kind": "write_proposal",
            "params": {"meal_type": "breakfast", "client_token": "tok-1"},
            "items": items, "requires_user_confirm": True,
            "client_token": "tok-1",
        }],
        "publication_allowed": False,
        "intent": {"connector": connector, "summary": "记录早餐",
                   "params": {"meal_type": "breakfast", "client_token": "tok-1"}},
        "blocked": [],
        "requires_confirmation": requires_confirmation,
        "requires_selection": requires_selection,
        "requires_quantity_review": bool(quantity_review),
        "quantity_review": list(quantity_review or []),
        "write_performed": False,
    }


def _snapshot(meal_id: int = 321, *, missing_nutrient: bool = False) -> dict:
    nutrients = {"calorie": {"known": 2, "missing": 0},
                 "protein": {"known": 2, "missing": 0},
                 "fat": {"known": 2, "missing": 0},
                 "carb": {"known": 2, "missing": 0}}
    if missing_nutrient:
        nutrients["protein"] = {"known": 1, "missing": 1}
    return {
        "meal_id": meal_id, "eat_date": "2026-11-17",
        "meal_type": "breakfast", "revision": 3, "snapshot_digest": "digest-1",
        "items": [
            {"item_id": 1, "food_id": 11, "food_name": "米饭",
             "eat_weight_g": 150, "status": "ok"},
            {"item_id": 2, "food_id": 22, "food_name": "煎蛋",
             "eat_weight_g": 55, "status": "ok"},
        ],
        "nutrition": {
            "totals": {"calorie": 268.4, "protein": 10.1,
                       "fat": 8.7, "carb": 46.2},
            "coverage": {
                "complete": not missing_nutrient, "items_total": 2,
                "items_counted": 2,
                "items_unresolved": 0 if not missing_nutrient else 1,
                "nutrients": nutrients, "limitations": [],
            },
            "calculation": {"scope": "meal"},
        },
    }


def _nutrition_output(status: str = "complete") -> dict:
    missing = [] if status == "complete" else [
        {"kind": "nutrient_coverage", "key": key,
         "reason": "missing=1，本次记录内该项不完整"}
        for key in ("dietFiber", "dha", "folicAcid")
    ]
    return {
        "status": status, "missing": missing, "issues": [],
        "headline": {"calorie": 268.4, "protein": 10.1},
        "nutrient_sum": {"totals": {"calorie": 268.4},
                         "complete": status == "complete",
                         "rule": "snapshot_authoritative"},
        "scope": "meal", "rule": "snapshot_authoritative_missing_not_zero",
        "snapshot_ref": {"meal_id": 321, "revision": 3},
        "reference_scope": {"daily_comparison_performed": False},
    }


def _build(tmp_path, *, outputs=None, failures=None, reader=None,
           constraint_reader=None):
    store = WorkflowRunStore(db_path=str(tmp_path / "runs.db"))
    dispatcher = FakeDispatcher(outputs=outputs, failures=failures)
    coordinator = PersonalDietCoordinator(
        store=store,
        catalog=WorkflowCatalog.isolated([PERSONAL_DIET_WORKFLOW_ID]),
        dispatcher_factory=lambda: dispatcher,
        snapshot_reader=reader or (lambda subject, actor, meal: _snapshot(meal)),
        # 旧用例不连记忆库：显式注入空读，避免读到开发机上的真实数据。
        constraint_reader=constraint_reader or (lambda subject: []),
    )
    return coordinator, dispatcher, store


# ---------------- 1. 正常记录一餐 ----------------

def test_normal_meal_record_and_nutrition(tmp_path):
    coordinator, dispatcher, _ = _build(
        tmp_path, outputs={"intake": _proposal(), "nutrition": _nutrition_output()})

    view = coordinator.submit(message="早餐吃了一碗米饭和一个煎蛋",
                              actor_id=ACTOR, subject_id=SUBJECT)

    assert view["status"] == "waiting_user"
    assert view["display_state"] == DS_WAITING_CONFIRM
    assert [s["role"] for s in [{"role": c["role"]} for c in dispatcher.calls]] == ["intake"]
    assert view["meal"] is None
    assert view["agent_states"]["personal.nutrition"]["state"] == "not_participated"

    done = coordinator.confirm_meal(run_id=view["run_id"], actor_id=ACTOR,
                                    subject_id=SUBJECT, meal_id=321)

    assert done["status"] == "succeeded"
    assert done["display_state"] == DS_NUTRITION_READY
    assert done["nutrition"]["headline"]["calorie"] == 268.4
    assert done["nutrition"]["daily_comparison_performed"] is False
    assert done["meal"]["meal_id"] == 321
    assert done["meal"]["revision"] == 3
    assert [c["role"] for c in dispatcher.calls] == ["intake", "nutrition"]


# ---------------- 2. 生熟/变体不明确 ----------------

def test_ambiguous_variant_waits_for_selection(tmp_path):
    output = _proposal(requires_confirmation=False, requires_selection=True)
    coordinator, dispatcher, _ = _build(tmp_path, outputs={"intake": output})

    view = coordinator.submit(message="吃了份鸡胸肉", actor_id=ACTOR,
                              subject_id=SUBJECT)

    assert view["status"] == "waiting_user"
    assert view["display_state"] == DS_WAITING_CONFIRM
    assert any(item["kind"] == "food_choice" for item in view["pending"])
    assert view["agent_states"]["personal.intake"]["state"] == "waiting"
    assert [c["role"] for c in dispatcher.calls] == ["intake"]


# ---------------- 3. 数量不明确 ----------------

def test_missing_quantity_asks_user(tmp_path):
    no_intent = {"status": "complete", "intent": None,
                 "requires_confirmation": False, "write_performed": False,
                 "missing": [], "issues": [], "proposed_actions": []}
    coordinator, dispatcher, _ = _build(tmp_path, outputs={"intake": no_intent})

    view = coordinator.submit(message="我今天早上吃了米饭", actor_id=ACTOR,
                              subject_id=SUBJECT)

    assert view["status"] == "waiting_user"
    assert any(item["kind"] == "quantity" for item in view["pending"])
    assert view["message"] == "等待补充份量"
    assert [c["role"] for c in dispatcher.calls] == ["intake"]


# ---------------- 4. 未确认不能保存 ----------------

def test_unconfirmed_run_never_reaches_nutrition(tmp_path):
    reads = []
    coordinator, dispatcher, store = _build(
        tmp_path, outputs={"intake": _proposal()},
        reader=lambda s, a, m: reads.append(m) or _snapshot(m))

    view = coordinator.submit(message="早餐一碗米饭一个煎蛋",
                              actor_id=ACTOR, subject_id=SUBJECT)

    assert view["status"] == "waiting_user"
    assert reads == []
    assert [c["role"] for c in dispatcher.calls] == ["intake"]
    assert store.get_step(view["run_id"], 0, "nutrition") is None
    assert view["meal"] is None


# ---------------- 5. 重复确认只跑一次营养 ----------------

def test_repeated_confirmation_replays_without_extra_meal(tmp_path):
    reads = []
    coordinator, dispatcher, _ = _build(
        tmp_path, outputs={"intake": _proposal(), "nutrition": _nutrition_output()},
        reader=lambda s, a, m: reads.append(m) or _snapshot(m))

    view = coordinator.submit(message="早餐一碗米饭一个煎蛋",
                              actor_id=ACTOR, subject_id=SUBJECT)
    first = coordinator.confirm_meal(run_id=view["run_id"], actor_id=ACTOR,
                                     subject_id=SUBJECT, meal_id=321)
    second = coordinator.confirm_meal(run_id=view["run_id"], actor_id=ACTOR,
                                      subject_id=SUBJECT, meal_id=321)

    assert reads == [321]
    assert [c["role"] for c in dispatcher.calls] == ["intake", "nutrition"]
    assert first["meal"]["meal_id"] == second["meal"]["meal_id"] == 321
    assert second["replayed"] is True


# ---------------- 6. 保存成功后读取失败，恢复不重复保存 ----------------

def test_snapshot_failure_then_retry_does_not_resave(tmp_path):
    calls = {"read": 0}

    def reader(subject, actor, meal):
        calls["read"] += 1
        if calls["read"] == 1:
            raise SnapshotReadError("NUTRITION_SNAPSHOT_UNAVAILABLE", "网关 502")
        return _snapshot(meal)

    coordinator, dispatcher, _ = _build(
        tmp_path, outputs={"intake": _proposal(), "nutrition": _nutrition_output()},
        reader=reader)

    view = coordinator.submit(message="早餐一碗米饭一个煎蛋",
                              actor_id=ACTOR, subject_id=SUBJECT)
    degraded = coordinator.confirm_meal(run_id=view["run_id"], actor_id=ACTOR,
                                        subject_id=SUBJECT, meal_id=321)

    assert degraded["status"] == "partial"
    assert degraded["display_state"] == DS_SAVED_PENDING_NUTRITION
    assert degraded["error_code"] == "NUTRITION_SNAPSHOT_UNAVAILABLE"
    assert [c["role"] for c in dispatcher.calls] == ["intake"]

    recovered = coordinator.retry_nutrition(run_id=view["run_id"],
                                            actor_id=ACTOR, subject_id=SUBJECT)

    assert recovered["status"] == "succeeded"
    assert calls["read"] == 2
    # 只重读了快照并跑营养：食记没有重跑，也没有第二次"保存"入口
    assert [c["role"] for c in dispatcher.calls] == ["intake", "nutrition"]


# ---------------- 7. 跨账号读取/操作被拒 ----------------

def test_cross_account_access_is_forbidden(tmp_path):
    coordinator, _, _ = _build(tmp_path, outputs={"intake": _proposal()})
    view = coordinator.submit(message="早餐一碗米饭", actor_id=ACTOR,
                              subject_id=SUBJECT)

    for call in (
        lambda: coordinator.get(run_id=view["run_id"], actor_id=OTHER,
                                subject_id=SUBJECT),
        lambda: coordinator.step_context(run_id=view["run_id"], step_id="intake",
                                         actor_id=OTHER, subject_id=SUBJECT),
        lambda: coordinator.confirm_meal(run_id=view["run_id"], actor_id=OTHER,
                                         subject_id=SUBJECT, meal_id=321),
    ):
        with pytest.raises(PersonalDietError) as exc:
            call()
        assert exc.value.code == ERR_RUN_FORBIDDEN
        assert exc.value.status_code == 403

    assert coordinator.latest(actor_id=OTHER, subject_id=SUBJECT) is None


# ---------------- 8. 取消后没有迟到写入 ----------------

def test_cancel_blocks_late_nutrition(tmp_path):
    reads = []
    coordinator, dispatcher, _ = _build(
        tmp_path, outputs={"intake": _proposal()},
        reader=lambda s, a, m: reads.append(m) or _snapshot(m))

    view = coordinator.submit(message="早餐一碗米饭", actor_id=ACTOR,
                              subject_id=SUBJECT)
    cancelled = coordinator.cancel(run_id=view["run_id"], actor_id=ACTOR,
                                   subject_id=SUBJECT)
    assert cancelled["display_state"] == "cancelled"

    with pytest.raises(PersonalDietError) as exc:
        coordinator.confirm_meal(run_id=view["run_id"], actor_id=ACTOR,
                                 subject_id=SUBJECT, meal_id=321)
    assert exc.value.code == ERR_RUN_CANCELLED
    assert reads == []
    assert [c["role"] for c in dispatcher.calls] == ["intake"]


# ---------------- 9. 重启后恢复 ----------------

def test_restart_recover_reuses_artifact(tmp_path):
    store_path = str(tmp_path / "runs.db")
    store = WorkflowRunStore(db_path=store_path)
    dispatcher1 = FakeDispatcher(outputs={"intake": _proposal()})
    first = PersonalDietCoordinator(
        store=store,
        catalog=WorkflowCatalog.isolated([PERSONAL_DIET_WORKFLOW_ID]),
        dispatcher_factory=lambda: dispatcher1,
        snapshot_reader=lambda s, a, m: _snapshot(m))
    view = first.submit(message="早餐一碗米饭", actor_id=ACTOR,
                        subject_id=SUBJECT)

    # 模拟进程重启：新实例、同一持久化库、全新执行器
    dispatcher2 = FakeDispatcher(outputs={"nutrition": _nutrition_output()})
    second = PersonalDietCoordinator(
        store=WorkflowRunStore(db_path=store_path),
        catalog=WorkflowCatalog.isolated([PERSONAL_DIET_WORKFLOW_ID]),
        dispatcher_factory=lambda: dispatcher2,
        snapshot_reader=lambda s, a, m: _snapshot(m))

    resumed = second.recover(run_id=view["run_id"], actor_id=ACTOR,
                             subject_id=SUBJECT)
    assert resumed["status"] == "waiting_user"
    assert resumed["recovery"] == {"reused": ["intake"], "rerun": []}
    assert dispatcher2.calls == []

    # 确认后重启：只补营养，不重跑食记
    second.confirm_meal(run_id=view["run_id"], actor_id=ACTOR,
                        subject_id=SUBJECT, meal_id=321)
    dispatcher3 = FakeDispatcher(outputs={"nutrition": _nutrition_output()})
    third = PersonalDietCoordinator(
        store=WorkflowRunStore(db_path=store_path),
        catalog=WorkflowCatalog.isolated([PERSONAL_DIET_WORKFLOW_ID]),
        dispatcher_factory=lambda: dispatcher3,
        snapshot_reader=lambda s, a, m: _snapshot(m))
    third.recover(run_id=view["run_id"], actor_id=ACTOR, subject_id=SUBJECT)
    assert dispatcher3.calls == []


# ---------------- 10. 办公室投影与后台状态一致 ----------------

def test_office_projection_matches_run_state(tmp_path):
    coordinator, _, store = _build(
        tmp_path, outputs={"intake": _proposal(), "nutrition": _nutrition_output()})
    view = coordinator.submit(message="早餐一碗米饭一个煎蛋",
                              actor_id=ACTOR, subject_id=SUBJECT)

    assert view["agent_states"]["chief"]["state"] == "waiting"
    assert view["agent_states"]["personal.intake"]["state"] == "waiting"
    assert view["agent_states"]["personal.nutrition"]["state"] == "not_participated"
    steps = {s["step_id"]: s for s in view["steps"]}
    assert steps["intake"]["status"] == "completed"
    assert "nutrition" not in steps

    done = coordinator.confirm_meal(run_id=view["run_id"], actor_id=ACTOR,
                                    subject_id=SUBJECT, meal_id=321)
    assert done["agent_states"]["chief"]["state"] == "done"
    assert done["agent_states"]["personal.intake"]["state"] == "done"
    assert done["agent_states"]["personal.nutrition"]["state"] == "done"
    persisted = store.get_step(view["run_id"], 0, "nutrition")
    assert persisted["status"] == "completed"


# ---------------- 上下文交接内容 ----------------

def test_step_context_carries_handoff_fields(tmp_path):
    coordinator, _, _ = _build(
        tmp_path, outputs={"intake": _proposal(), "nutrition": _nutrition_output()})
    view = coordinator.submit(message="早餐一碗米饭一个煎蛋",
                              actor_id=ACTOR, subject_id=SUBJECT)
    coordinator.confirm_meal(run_id=view["run_id"], actor_id=ACTOR,
                             subject_id=SUBJECT, meal_id=321)

    intake_ctx = coordinator.step_context(run_id=view["run_id"],
                                          step_id="intake",
                                          actor_id=ACTOR, subject_id=SUBJECT)
    assert intake_ctx["output"]["client_token"] == "tok-1"
    assert intake_ctx["inputs"]["message"] == "早餐一碗米饭一个煎蛋"

    nutrition_ctx = coordinator.step_context(run_id=view["run_id"],
                                             step_id="nutrition",
                                             actor_id=ACTOR, subject_id=SUBJECT)
    handoff = nutrition_ctx["upstream"][0]
    assert handoff["step_id"] == "intake"
    assert handoff["artifact_digest"]
    assert nutrition_ctx["confirmed"][0]["food_id"] == 11
    assert nutrition_ctx["inputs"]["meal"]["meal_id"] == 321
    assert nutrition_ctx["inputs"]["meal"]["revision"] == 3


# ---------------- 11. partial 必须在气泡/角色/步骤三处一致 ----------------

def test_partial_state_is_consistent_across_projections(tmp_path):
    """营养只读到一部分时，步骤轨道、角色状态、整单状态都必须是 partial。"""

    coordinator, _, store = _build(
        tmp_path,
        outputs={"intake": _proposal(),
                 "nutrition": _nutrition_output("partial")})
    view = coordinator.submit(message="早餐两个鸡蛋", actor_id=ACTOR,
                              subject_id=SUBJECT)

    done = coordinator.confirm_meal(run_id=view["run_id"], actor_id=ACTOR,
                                    subject_id=SUBJECT, meal_id=321)

    assert done["status"] == "partial"
    assert done["display_state"] == "partial"
    # 气泡/角色详情读 agent_states，步骤轨道读 steps；三处不能一说 done 一说 partial
    assert done["agent_states"]["personal.nutrition"]["state"] == "partial"
    assert done["agent_states"]["chief"]["state"] == "partial"
    step = next(s for s in done["steps"] if s["step_id"] == "nutrition")
    assert step["status"] == "partial"
    # 缺了哪几项必须出现在 missing 里（前端据此点名，不补零）
    assert {item.get("key") for item in done["missing"]} == {
        "dietFiber", "dha", "folicAcid"}

    # 刷新（重新读持久化 run）后结论不变
    persisted = store.get(view["run_id"])
    refreshed = coordinator.view(persisted, actor_id=ACTOR, subject_id=SUBJECT)
    assert refreshed["status"] == "partial"
    assert refreshed["agent_states"]["personal.nutrition"]["state"] == "partial"


# ---------------- 12. 同一句重复发送只保留一条任务 ----------------

def test_same_message_resent_reuses_single_run(tmp_path):
    coordinator, dispatcher, _ = _build(
        tmp_path, outputs={"intake": _proposal()})

    first = coordinator.submit(message="帮我记一下早餐吃了两个鸡蛋",
                               actor_id=ACTOR, subject_id=SUBJECT)
    second = coordinator.submit(message="帮我记一下早餐吃了两个鸡蛋",
                                actor_id=ACTOR, subject_id=SUBJECT)

    assert second["run_id"] == first["run_id"]
    assert second["replayed"] is True
    assert second.get("deduplicated") == "same_message_in_flight"
    # 只跑了一次解析，也就只有一条任务
    assert [c["role"] for c in dispatcher.calls] == ["intake"]


# ---------------- 13. 最终确认值进入审计且区分估算/用户指定 ----------------

def test_confirmed_items_audit_keeps_weight_source(tmp_path):
    coordinator, _, _ = _build(
        tmp_path, outputs={"intake": _proposal(), "nutrition": _nutrition_output()})
    view = coordinator.submit(message="早餐两个鸡蛋", actor_id=ACTOR,
                              subject_id=SUBJECT)

    done = coordinator.confirm_meal(
        run_id=view["run_id"], actor_id=ACTOR, subject_id=SUBJECT, meal_id=321,
        items=[
            {"food_id": 22, "food_name": "煎蛋", "eat_weight": 120,
             "weight_source": "user"},
            {"food_id": 11, "food_name": "米饭", "eat_weight": 150,
             "weight_source": "estimated"},
        ])

    audit = done["confirmed_items"]
    assert [row["eat_weight_g"] for row in audit] == [120, 150]
    assert [row["weight_source"] for row in audit] == ["user", "estimated"]
    ctx = coordinator.step_context(run_id=view["run_id"], step_id="intake",
                                   actor_id=ACTOR, subject_id=SUBJECT)
    assert [row["weight_source"] for row in ctx["confirmed"]] == ["user", "estimated"]


# ---------------- 14. 待确认项带出估算来源与变体 ----------------

def test_quantity_review_exposes_estimate_basis_and_variants(tmp_path):
    review = [{
        "item": 0, "food_name": "鸡蛋", "eat_weight": 100, "unit": "个",
        "amount_text": "2个", "weight_basis": "按 1个≈50g 折算",
        "variants": [{"food_id": 31, "food_name": "鸡蛋(全,煮)", "state": "煮"}],
        "reason": "按 1个≈50g 折算",
    }]
    coordinator, _, _ = _build(
        tmp_path, outputs={"intake": _proposal(quantity_review=review)})

    view = coordinator.submit(message="早餐两个鸡蛋", actor_id=ACTOR,
                              subject_id=SUBJECT)
    pending = [p for p in view["pending"] if p["kind"] == "quantity_review"]
    assert pending and pending[0]["amount_text"] == "2个"
    assert pending[0]["weight_basis"] == "按 1个≈50g 折算"
    assert pending[0]["variants"][0]["food_name"] == "鸡蛋(全,煮)"


# ---------------- 15. 记忆 P2 第二批：解析不注入 / 卡片提示 / 只落候选 ----------------

def test_parse_step_payload_contains_no_memory(tmp_path):
    """解析步骤输入只认原文与用法：没有记忆/事实注入字段。"""
    coordinator, dispatcher, _ = _build(
        tmp_path, outputs={"intake": _proposal()})
    coordinator.submit(message="早餐吃了一碗米饭", actor_id=ACTOR,
                       subject_id=SUBJECT)

    step_inputs = dispatcher.calls[0]["payload"]["steps"][0]["inputs"]
    assert set(step_inputs) == {"message", "usage", "preview_validate"}
    assert not any("memory" in str(key).lower() or "facts" in str(key).lower()
                   for key in step_inputs)


def test_confirmation_card_shows_known_constraints_only(tmp_path):
    rows = [
        {"id": "m1", "kind": "constraint", "content": "对花生过敏"},
        {"id": "m2", "kind": "constraint", "content": "不吃香菜"},
    ]
    coordinator, _, _ = _build(
        tmp_path, outputs={"intake": _proposal(), "nutrition": _nutrition_output()},
        constraint_reader=lambda subject: rows)

    view = coordinator.submit(message="早餐吃了一碗米饭", actor_id=ACTOR,
                              subject_id=SUBJECT)
    known = view["proposal"]["known_constraints"]
    assert known["count"] == 2
    assert known["source"] == "memory_confirmed"
    assert known["display_only"] is True
    assert [item["content"] for item in known["items"]] == ["对花生过敏", "不吃香菜"]
    # 只是提示：解析结果与待确认项不因记忆发生改写。
    assert view["proposal"]["items"][0]["food_name"] == "米饭"
    assert any(item["kind"] == "confirmation" for item in view["pending"])

    done = coordinator.confirm_meal(run_id=view["run_id"], actor_id=ACTOR,
                                    subject_id=SUBJECT, meal_id=321)
    assert done["known_constraints"] is None
    assert "known_constraints" not in (done["proposal"] or {})


def test_default_constraint_reader_uses_confirmed_memory_only(tmp_path, monkeypatch):
    from memory import store as mstore
    from memory.store import KIND_CONSTRAINT, MemoryStore

    mem = MemoryStore(db_path=str(tmp_path / "memories.db"))
    mem.add(SUBJECT, "对花生过敏", KIND_CONSTRAINT)
    mem.add(SUBJECT, "不吃香菜", KIND_CONSTRAINT, confirmation="pending")
    monkeypatch.setattr(mstore, "memory_store", mem)

    dispatcher = FakeDispatcher(outputs={"intake": _proposal()})
    coordinator = PersonalDietCoordinator(
        store=WorkflowRunStore(db_path=str(tmp_path / "runs.db")),
        catalog=WorkflowCatalog.isolated([PERSONAL_DIET_WORKFLOW_ID]),
        dispatcher_factory=lambda: dispatcher,
        snapshot_reader=lambda s, a, m: _snapshot(m),
    )
    view = coordinator.submit(message="早餐一碗米饭", actor_id=ACTOR,
                              subject_id=SUBJECT)

    known = view["known_constraints"]
    assert known["read_ok"] is True
    assert known["count"] == 1
    assert known["items"][0]["content"] == "对花生过敏"


def test_confirmed_write_only_creates_memory_candidates(tmp_path, monkeypatch):
    """写入完成后只落 pending 候选：不写 memories、不自动确认。"""
    from memory import store as mstore
    from memory.store import MemoryStore

    mem = MemoryStore(db_path=str(tmp_path / "memories.db"))
    monkeypatch.setattr(mstore, "memory_store", mem)

    coordinator, _, _ = _build(
        tmp_path, outputs={"intake": _proposal(), "nutrition": _nutrition_output()})
    message = "我最近在减脂，早餐吃了一碗米饭"
    view = coordinator.submit(message=message, actor_id=ACTOR,
                              subject_id=SUBJECT)

    # 解析阶段未写任何记忆/候选。
    assert mem.list_candidates(SUBJECT) == []
    assert mem.list(SUBJECT, limit=100) == []

    done = coordinator.confirm_meal(run_id=view["run_id"], actor_id=ACTOR,
                                    subject_id=SUBJECT, meal_id=321)

    assert done["memory_candidates"] == {
        "proposed": 1, "stored": 1, "auto_write": False, "error": ""}
    candidates = mem.list_candidates(SUBJECT)
    assert [item["content"] for item in candidates] == ["正在减脂"]
    assert candidates[0]["kind"] == "goal"
    assert candidates[0]["status"] == "pending"
    # 没有自动写库：memories 仍为空。
    assert mem.list(SUBJECT, limit=100) == []

    # 同一餐重复确认是回放，不会重复抽取候选。
    again = coordinator.confirm_meal(run_id=view["run_id"], actor_id=ACTOR,
                                     subject_id=SUBJECT, meal_id=321)
    assert again["replayed"] is True
    assert len(mem.list_candidates(SUBJECT)) == 1
