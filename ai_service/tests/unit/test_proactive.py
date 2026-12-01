# -*- coding: utf-8 -*-
"""P3-P2 主动式触达测试：状态存储 / 规则引擎 / 交付编排 / 路由端点。

分四层：
1. 状态存储（opt-in / 冷却 / 频控 / 去重 / 状态流转 / TTL）
2. 规则引擎（P1 起数据经 agent/data_tools 走 Java 内部端点回拉，
   测试注入假数据提供者模拟该口径，验证命中与不命中的边界）
3. 交付编排（去重窗口 / 每日频控 / 过回滚门落 generation / 并发兜底）
4. 路由层（TestClient 只挂 proactive router，隔离三个端点）
"""

import os
import sqlite3
import sys
import threading
import time
from datetime import date, datetime, timedelta

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from config.settings import settings  # noqa: E402
from generations.store import GenerationStore  # noqa: E402
from proactive.engine import (  # noqa: E402
    LUNCH_CARB_RATIO_THRESHOLD,
    ProactiveCandidate,
    ProactiveEngine,
)
from proactive.store import (  # noqa: E402
    STATUS_DELIVERED,
    STATUS_DISMISSED,
    STATUS_RECALLED,
    ProactiveStore,
)


# ============================================================
# 公共夹具
# ============================================================

TODAY = date(2026, 10, 14)


def _pstore(tmp_path, name="proactive_test.db"):
    return ProactiveStore(db_path=str(tmp_path / name))


def _gen_store(tmp_path):
    return GenerationStore(db_path=str(tmp_path / "gen_test.db"))


class FakeProvider:
    """假数据提供者：模拟 agent.data_tools 的三个接口（P1 工具回拉）。

    - ``exercises=None`` / ``meals=None`` → 该工具"失败/无数据"，返回 None；
    - ``fail=True`` → 所有工具调用抛异常（模拟 Java 不可达，供降级测试）。
    """

    def __init__(self, crowd="普通人", exercises=None, meals=None, fail=False):
        self._crowd = crowd
        self._exercises = exercises
        self._meals = meals
        self._fail = fail

    def user_profile(self, user_id):
        if self._fail:
            raise RuntimeError("tools down")
        return {"crowd_type": self._crowd}

    def exercise_recent(self, user_id, days=30):
        if self._fail:
            raise RuntimeError("tools down")
        return {"records": self._exercises} if self._exercises is not None else None

    def diet_recent(self, user_id, days=7):
        if self._fail:
            raise RuntimeError("tools down")
        return {"meals": self._meals} if self._meals is not None else None


def _fake_engine(tmp_path, provider=None, recorder=None, store=None):
    """构造隔离的 engine：临时库 + 可注入假 provider / recorder。"""
    return ProactiveEngine(
        store=store or _pstore(tmp_path),
        generation_recorder=recorder,
        data_provider=provider or FakeProvider(),
    )


def _exercise(day, status="approved"):
    return {"record_date": day, "status": status, "exercise_type": "快走", "duration_min": 30}


def _lunch(day, kcal=650.0, carb_g=140.0, meal_type="午餐"):
    """一条午餐记录（工具返回形态）。米饭 500g ≈ kcal650 / carb140g → 碳水比 86%。"""
    return {"eat_date": day, "meal_type": meal_type, "kcal": kcal, "carb_g": carb_g}


def _recorder(gen_store, calls):
    def rec(gen_type, content, **kwargs):
        calls.append({"type": gen_type, "content": content, **kwargs})
        return gen_store.record(gen_type, content, **kwargs)
    return rec


# ============================================================
# 1. 状态存储层
# ============================================================

def test_opt_in_defaults_false_and_toggles(tmp_path):
    s = _pstore(tmp_path)
    assert s.get_state("1")["opt_in"] is False
    s.set_opt_in("1", True)
    assert s.is_opted_in("1") is True
    s.set_opt_in("1", False)
    assert s.is_opted_in("1") is False


def test_eval_cooldown(tmp_path):
    s = _pstore(tmp_path)
    assert s.can_evaluate("1", 30) is True     # 从未评估过
    s.mark_evaluated("1")
    assert s.can_evaluate("1", 30) is False    # 刚评估过，冷却中
    assert s.can_evaluate("1", 0) is True      # 0 分钟冷却立即放行


def test_freq_cap_counting(tmp_path):
    s = _pstore(tmp_path)
    day_start = "2026-10-14T00:00:00"
    r1 = s.record_delivery(user_id="1", rule_id="a", generation_id="g1")
    s.record_delivery(user_id="1", rule_id="b", generation_id="g2")
    s.record_delivery(user_id="2", rule_id="a", generation_id="g3")  # 他人的不算
    assert s.count_delivered_since("1", day_start) == 2
    assert r1["status"] == STATUS_DELIVERED


def test_status_transitions_and_idempotence(tmp_path):
    s = _pstore(tmp_path)
    s.record_delivery(user_id="1", rule_id="a", generation_id="g1")
    d = s.update_status("1", "g1", STATUS_DISMISSED)
    assert d["status"] == STATUS_DISMISSED and d["dismissed_at"]
    # 幂等：再 dismiss 不覆盖时间戳
    ts = d["dismissed_at"]
    d2 = s.update_status("1", "g1", STATUS_DISMISSED)
    assert d2["dismissed_at"] == ts
    # 未知 id 返回 None
    assert s.update_status("1", "nope", STATUS_RECALLED) is None


def test_pending_deliveries_ttl_filter(tmp_path):
    s = _pstore(tmp_path)
    s.record_delivery(user_id="1", rule_id="a", generation_id="g1")
    old = s.record_delivery(user_id="1", rule_id="b", generation_id="g2")
    # 手工把 delivered_at 改到 48 小时前（模拟过期）
    conn = sqlite3.connect(s.db_path)
    conn.execute("UPDATE proactive_deliveries SET delivered_at=? WHERE id=?",
                 ((datetime.now() - timedelta(hours=48)).isoformat(timespec="seconds"),
                  old["delivery_id"]))
    conn.commit()
    conn.close()
    pending = s.pending_deliveries("1", ttl_hours=24)
    assert [p["generation_id"] for p in pending] == ["g1"]
    # dismiss 后不再 pending
    s.update_status("1", "g1", STATUS_DISMISSED)
    assert s.pending_deliveries("1", ttl_hours=24) == []


# ============================================================
# 2. 规则引擎层（P1 起数据经 data_tools —— 注入假 provider）
# ============================================================

def test_exercise_gap_fires(tmp_path):
    eng = _fake_engine(tmp_path, provider=FakeProvider(
        exercises=[_exercise("2026-10-08")]))          # 距今 6 天
    cands = eng.evaluate_rules(5, today=TODAY)
    assert len(cands) == 1
    assert cands[0].rule_id == "exercise_gap"
    assert "6 天" in cands[0].content


def test_exercise_gap_ignores_non_approved(tmp_path):
    """pending 记录不算数（只有 approved 才更新"最近运动"）。"""
    eng = _fake_engine(tmp_path, provider=FakeProvider(
        exercises=[_exercise("2026-10-14", status="pending"),
                   _exercise("2026-10-08", status="approved")]))
    cands = eng.evaluate_rules(5, today=TODAY)
    assert cands and "6 天" in cands[0].content


def test_exercise_gap_not_fires_when_recent(tmp_path):
    eng = _fake_engine(tmp_path, provider=FakeProvider(
        exercises=[_exercise("2026-10-12")]))          # 距今 2 天
    assert eng.evaluate_rules(5, today=TODAY) == []


def test_exercise_gap_not_fires_without_history(tmp_path):
    eng = _fake_engine(tmp_path, provider=FakeProvider(exercises=[]))
    assert eng.evaluate_rules(5, today=TODAY) == []


def test_exercise_gap_generic_phrasing_for_long_gap(tmp_path):
    """超长 gap 不再裸报天数（59 天写成"超过 1 个月"更自然）。"""
    eng = _fake_engine(tmp_path, provider=FakeProvider(
        exercises=[_exercise("2026-08-16")]))
    cands = eng.evaluate_rules(5, today=TODAY)
    assert "超过 1 个月" in cands[0].content


def test_lunch_carb_streak_fires(tmp_path):
    eng = _fake_engine(tmp_path, provider=FakeProvider(
        meals=[_lunch("2026-10-13"), _lunch("2026-10-14")]))   # 两日高碳水午餐
    cands = eng.evaluate_rules(6, today=TODAY)
    assert len(cands) == 1 and cands[0].rule_id == "lunch_carb_streak"
    # 文案口径：取的是"最近 N 个有午餐记录的日期"，对用户说"最近 N 次"（P2-4）
    assert "最近 2 次" in cands[0].content
    assert "连续 2 天" not in cands[0].content


def test_lunch_carb_streak_breaks_on_low_day(tmp_path):
    """断掉一条非高碳水 → 不命中（连续语义）。"""
    eng = _fake_engine(tmp_path, provider=FakeProvider(
        meals=[_lunch("2026-10-13"), _lunch("2026-10-14", carb_g=0.0)]))
    assert eng.evaluate_rules(7, today=TODAY) == []


def test_lunch_carb_streak_ignores_stale_data(tmp_path):
    """最近一次午餐已是几天前 → 数据陈旧，不打扰。"""
    eng = _fake_engine(tmp_path, provider=FakeProvider(
        meals=[_lunch("2026-10-08"), _lunch("2026-10-09")]))
    assert eng.evaluate_rules(6, today=TODAY) == []


def test_lunch_carb_streak_ignores_other_meal_types(tmp_path):
    """晚餐高碳水不算（规则只看午餐）。"""
    eng = _fake_engine(tmp_path, provider=FakeProvider(
        meals=[_lunch("2026-10-13", meal_type="晚餐"),
               _lunch("2026-10-14", meal_type="晚餐")]))
    assert eng.evaluate_rules(6, today=TODAY) == []


def test_lunch_carb_ratio_boundary(tmp_path):
    """阈值边界：恰好 55.0% 命中；53.1% 不命中。

    数值口径：碳水能量 = 碳水g×4；比 = 碳水能量/总热量。
    - kcal 456.2 / carb 62.7g → 54.98% → round 55.0 ✓
    - kcal 472.7 / carb 62.7g → 53.05% → round 53.1 ✗
    """
    def build(kcal):
        return _fake_engine(tmp_path, provider=FakeProvider(meals=[
            _lunch("2026-10-13", kcal=kcal, carb_g=62.7),
            _lunch("2026-10-14", kcal=kcal, carb_g=62.7),
        ]))

    assert len(build(456.2).evaluate_rules(8, today=TODAY)) == 1   # 55.0 命中
    assert build(472.7).evaluate_rules(8, today=TODAY) == []       # 53.1 不命中


def test_tool_failure_returns_empty(tmp_path):
    """数据工具不可达 → 评估整体跳过（宁可少推，不可乱推）。"""
    eng = _fake_engine(tmp_path, provider=FakeProvider(fail=True))
    assert eng.evaluate_rules(1, today=TODAY) == []


def test_tool_empty_responses_return_empty(tmp_path):
    """工具返回 None（无数据/失败）→ 无候选、不抛错。"""
    eng = _fake_engine(tmp_path, provider=FakeProvider(exercises=None, meals=None))
    assert eng.evaluate_rules(1, today=TODAY) == []


def test_crowd_tip_injected_from_profile(tmp_path):
    """人群提示语经 user_profile 工具注入（糖尿病 → 餐后散步提示）。"""
    eng = _fake_engine(tmp_path, provider=FakeProvider(
        crowd="糖尿病", exercises=[_exercise("2026-10-08")]))
    cands = eng.evaluate_rules(5, today=TODAY)
    assert "餐后 30 分钟散步" in cands[0].content


# ============================================================
# 3. 交付编排层（去重 / 频控 / 过门）
# ============================================================

def _cand(rule_id="exercise_gap", content="【运动提醒】该运动了"):
    return ProactiveCandidate(rule_id=rule_id, title="运动提醒",
                              content=content, meta={"gap_days": 5})


def test_deliver_records_generation_and_delivery(tmp_path):
    gen_store = _gen_store(tmp_path)
    calls = []
    eng = _fake_engine(tmp_path, recorder=_recorder(gen_store, calls))
    newly = eng.deliver_candidates(1, [_cand()])
    assert len(newly) == 1
    assert calls[0]["type"] == "proactive_notification"
    # 过门：generation 存在且 active
    gid = newly[0]["notification_id"]
    assert gen_store.is_active(gid) is True
    assert newly[0]["actions"] == ["dismiss", "recall"]


def test_deliver_dedup_within_window(tmp_path):
    gen_store = _gen_store(tmp_path)
    calls = []
    eng = _fake_engine(tmp_path, recorder=_recorder(gen_store, calls))
    eng.deliver_candidates(1, [_cand()])
    # 窗口内同规则再次候选 → 跳过（不重复打扰）
    newly2 = eng.deliver_candidates(1, [_cand()])
    assert newly2 == []
    assert len(calls) == 1


def test_deliver_freq_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "PROACTIVE_FREQ_CAP", 1)
    gen_store = _gen_store(tmp_path)
    calls = []
    eng = _fake_engine(tmp_path, recorder=_recorder(gen_store, calls))
    newly = eng.deliver_candidates(1, [
        _cand("exercise_gap", "A"),
        _cand("lunch_carb_streak", "B"),
    ])
    assert len(newly) == 1                          # 上限 1 → 只发第一条
    assert calls[0]["meta"]["rule_id"] == "exercise_gap"   # 按优先级顺序


def test_payload_requires_opt_in(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "PROACTIVE_OPT_IN_REQUIRED", True)
    gen_store = _gen_store(tmp_path)
    eng = _fake_engine(tmp_path, recorder=_recorder(gen_store, []))
    p1 = eng.notifications_payload(1)
    assert p1["opt_in"] is False and p1["notifications"] == []
    # opt-in 后 force 评估（无 health.db → 无候选，但流程走通）
    eng.store.set_opt_in(1, True)
    p2 = eng.notifications_payload(1, force=True)
    assert p2["opt_in"] is True and p2["evaluated"] is True


def test_payload_disabled_globally(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "PROACTIVE_ENABLED", False)
    eng = _fake_engine(tmp_path, recorder=_recorder(_gen_store(tmp_path), []))
    p = eng.notifications_payload(1)
    assert p["enabled"] is False and p["notifications"] == []


def test_visible_filters_recalled_generations(tmp_path, monkeypatch):
    """内容层被召回后，横幅列表必须同步消失（回滚门的实际价值）。"""
    monkeypatch.setattr(settings, "PROACTIVE_OPT_IN_REQUIRED", False)
    gen_store = _gen_store(tmp_path)
    monkeypatch.setattr("generations.store.generation_store", gen_store)
    eng = _fake_engine(tmp_path, recorder=_recorder(gen_store, []))
    newly = eng.deliver_candidates(1, [_cand()])
    gid = newly[0]["notification_id"]
    assert len(eng.visible_notifications(1)) == 1
    gen_store.recall(gid, user_id=1, reason="误触达")
    assert eng.visible_notifications(1) == []


# ============================================================
# 4. 路由层（TestClient 挂 proactive router）
# ============================================================

def _client(tmp_path, monkeypatch, *, recorder_calls=None):
    import routers.proactive as pr

    gen_store = _gen_store(tmp_path)
    eng = _fake_engine(
        tmp_path, recorder=_recorder(gen_store, recorder_calls if recorder_calls is not None else []))
    monkeypatch.setattr(pr, "proactive_engine", eng)
    monkeypatch.setattr(pr, "generation_store", gen_store)
    monkeypatch.setattr("generations.store.generation_store", gen_store)
    app = FastAPI()
    app.include_router(pr.router)
    return TestClient(app), eng, gen_store


def test_route_notifications_and_optin_flow(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "PROACTIVE_OPT_IN_REQUIRED", True)
    client, eng, _ = _client(tmp_path, monkeypatch)

    r = client.get("/api/v1/proactive/notifications", params={"user_id": "1"})
    assert r.status_code == 200
    body = r.json()["data"]
    assert body["opt_in"] is False and body["notifications"] == []

    r = client.post("/api/v1/proactive/opt-in", json={"user_id": 1, "enabled": True})
    assert r.json()["data"]["opt_in"] is True

    # opt-in + force 评估（隔离环境无 health.db → 空列表，但 evaluated=True）
    r = client.get("/api/v1/proactive/notifications",
                   params={"user_id": "1", "force": "true"})
    assert r.json()["data"]["evaluated"] is True


def test_route_action_dismiss_and_recall(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "PROACTIVE_OPT_IN_REQUIRED", False)
    client, eng, gen_store = _client(tmp_path, monkeypatch)

    # 直接交付一条（绕过规则）
    newly = eng.deliver_candidates(1, [_cand()])
    gid = newly[0]["notification_id"]

    # dismiss：横幅消失、内容层不动
    r = client.post("/api/v1/proactive/action",
                    json={"user_id": 1, "notification_id": gid, "action": "dismiss"})
    assert r.json()["data"]["status"] == "dismissed"
    assert gen_store.is_active(gid) is True           # dismiss ≠ recall

    # 再交付一条并 recall：内容层同步 recalled
    newly2 = eng.deliver_candidates(
        1, [_cand("lunch_carb_streak", "【饮食提醒】B")])
    gid2 = newly2[0]["notification_id"]
    r = client.post("/api/v1/proactive/action",
                    json={"user_id": 1, "notification_id": gid2,
                          "action": "recall", "reason": "不适用"})
    data = r.json()["data"]
    assert data["status"] == "recalled"
    assert data["generation_status"] == "recalled"
    assert gen_store.is_active(gid2) is False
    assert gen_store.get(gid2)["recall_reason"] == "不适用"


def test_route_action_validation(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    r = client.post("/api/v1/proactive/action",
                    json={"user_id": 1, "notification_id": "x", "action": "explode"})
    assert r.json()["code"] == 400
    r = client.get("/api/v1/proactive/notifications")
    assert r.json()["code"] == 400


# ============================================================
# 5. 回归修复测试（审计确认问题）
#    P1-1 并发重复交付 / P1-2 写竞争不 500 / P2-2 终态如实回报 /
#    P2-3 meta 容错 / P3-1 未来日期
# ============================================================

# ---- P1-1：并发下同一规则只落一条 delivered ----

def test_record_delivery_live_unique_and_partial(tmp_path):
    """部分唯一索引兜底：同规则已有 delivered → 再插 IntegrityError；
    dismiss/recall 后（终态行不受索引约束）允许再次交付。"""
    s = _pstore(tmp_path)
    s.record_delivery(user_id="1", rule_id="a", generation_id="g1")
    with pytest.raises(sqlite3.IntegrityError):
        s.record_delivery(user_id="1", rule_id="a", generation_id="g2")
    s.update_status("1", "g1", STATUS_DISMISSED)      # 终态后释放 delivered 名额
    d = s.record_delivery(user_id="1", rule_id="a", generation_id="g3")
    assert d["status"] == STATUS_DELIVERED


def test_live_unique_index_migration_dedupes(tmp_path):
    """旧库残留并发重复 delivered 行 → 建库时清理（保留最小 id）再建索引；
    重复执行 ensure_table 幂等不报错。"""
    db = str(tmp_path / "legacy.db")
    now_iso = datetime.now().isoformat(timespec="seconds")
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE proactive_deliveries ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,"
        " rule_id TEXT NOT NULL, generation_id TEXT NOT NULL, content TEXT,"
        " status TEXT NOT NULL DEFAULT 'delivered', delivered_at TIMESTAMP,"
        " dismissed_at TIMESTAMP, recalled_at TIMESTAMP, meta TEXT)")
    conn.execute(
        "INSERT INTO proactive_deliveries "
        "(user_id, rule_id, generation_id, status, delivered_at) "
        "VALUES ('1', 'a', 'g1', 'delivered', ?)", (now_iso,))
    conn.execute(
        "INSERT INTO proactive_deliveries "
        "(user_id, rule_id, generation_id, status, delivered_at) "
        "VALUES ('1', 'a', 'g2', 'delivered', ?)", (now_iso,))   # 并发重复行
    conn.execute(
        "INSERT INTO proactive_deliveries "
        "(user_id, rule_id, generation_id, status, delivered_at) "
        "VALUES ('1', 'a', 'g3', 'dismissed', ?)", (now_iso,))   # 终态行不受约束
    conn.commit()
    conn.close()

    s = ProactiveStore(db_path=db)                    # ensure_table：去重 + 建索引
    live = s.pending_deliveries("1", ttl_hours=24)
    assert [d["generation_id"] for d in live] == ["g1"]   # 保留最小 id
    conn = sqlite3.connect(db)
    assert conn.execute(
        "SELECT COUNT(*) FROM proactive_deliveries").fetchone()[0] == 2  # dismissed 行保留
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index' "
        "AND name='idx_pd_live'").fetchone() is not None
    conn.close()
    # 幂等：再跑一次迁移不报错、不误删
    s.ensure_table()
    assert [d["generation_id"] for d in s.pending_deliveries("1", 24)] == ["g1"]
    # 索引生效后同规则再插 delivered 被拒
    with pytest.raises(sqlite3.IntegrityError):
        s.record_delivery(user_id="1", rule_id="a", generation_id="g4")


def test_deliver_concurrent_dedup(tmp_path):
    """并发 4 线程交付同一规则：唯一索引 + IntegrityError 静默跳过 →
    该用户该规则最终只有 1 条 delivered（两个标签页不会看到两条相同横幅）。"""
    gen_store = _gen_store(tmp_path)
    eng = _fake_engine(tmp_path, recorder=_recorder(gen_store, []))
    results = []
    lock = threading.Lock()
    barrier = threading.Barrier(4)

    def worker():
        barrier.wait(timeout=10)                      # 尽量同时进入，放大竞争窗口
        newly = eng.deliver_candidates(1, [_cand()])
        with lock:
            results.extend(newly)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive()                       # 不允许有线程异常挂住

    assert len(results) == 1
    live = eng.store.pending_deliveries(1, ttl_hours=24)
    assert len(live) == 1


# ---- P1-2：SQLite 并发写竞争不打成 500 ----

def test_write_with_retry_recovers_then_raises(monkeypatch):
    """写路径重试：间歇 OperationalError 重试后成功；持续失败原样抛出。"""
    from proactive.store import _write_with_retry

    monkeypatch.setattr(time, "sleep", lambda *_: None)
    attempts = []

    @_write_with_retry
    def flaky():
        attempts.append(1)
        if len(attempts) < 3:
            raise sqlite3.OperationalError("database is locked")
        return "ok"

    assert flaky() == "ok"
    assert len(attempts) == 3

    attempts.clear()

    @_write_with_retry
    def always_busy():
        attempts.append(1)
        raise sqlite3.OperationalError("attempt to write a readonly database")

    with pytest.raises(sqlite3.OperationalError):
        always_busy()
    assert len(attempts) == 3                         # 1 次 + 2 次重试后抛出


def test_route_optin_write_conflict_returns_retry(tmp_path, monkeypatch):
    """opt-in 写竞争（重试后仍失败）→ 200 + ok:False，不 500。"""
    client, eng, _ = _client(tmp_path, monkeypatch)

    def boom(*args, **kwargs):
        raise sqlite3.OperationalError("attempt to write a readonly database")

    monkeypatch.setattr(eng.store, "set_opt_in", boom)
    r = client.post("/api/v1/proactive/opt-in", json={"user_id": 1, "enabled": True})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["ok"] is False
    assert "重试" in data["message"]


def test_route_dismiss_write_conflict_returns_retry(tmp_path, monkeypatch):
    """dismiss 写竞争 → 200 + ok:False，不 500。"""
    client, eng, _ = _client(tmp_path, monkeypatch)
    gid = eng.deliver_candidates(1, [_cand()])[0]["notification_id"]

    def boom(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(eng.store, "update_status", boom)
    r = client.post("/api/v1/proactive/action",
                    json={"user_id": 1, "notification_id": gid, "action": "dismiss"})
    assert r.status_code == 200
    assert r.json()["data"]["ok"] is False


def test_route_recall_survives_delivery_write_conflict(tmp_path, monkeypatch):
    """recall 第二步（交付状态更新）写竞争 → 不 500；
    generation 已撤回是既成事实，返回部分成功 + 明示。"""
    client, eng, gen_store = _client(tmp_path, monkeypatch)
    gid = eng.deliver_candidates(1, [_cand()])[0]["notification_id"]

    def boom(*args, **kwargs):
        raise sqlite3.OperationalError("attempt to write a readonly database")

    monkeypatch.setattr(eng.store, "update_status", boom)
    r = client.post("/api/v1/proactive/action",
                    json={"user_id": 1, "notification_id": gid, "action": "recall"})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["ok"] is False
    assert data["delivery_updated"] is False
    assert gen_store.is_active(gid) is False          # 内容层已撤回
    assert eng.visible_notifications(1) == []         # 横幅已不可见


def test_route_recall_survives_generation_write_conflict(tmp_path, monkeypatch):
    """recall 第一步（内容层撤回）写竞争 → 不 500，交由用户重试。"""
    client, eng, gen_store = _client(tmp_path, monkeypatch)
    gid = eng.deliver_candidates(1, [_cand()])[0]["notification_id"]

    def boom(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(gen_store, "recall", boom)
    r = client.post("/api/v1/proactive/action",
                    json={"user_id": 1, "notification_id": gid, "action": "recall"})
    assert r.status_code == 200
    assert r.json()["data"]["ok"] is False
    assert gen_store.is_active(gid) is True           # 未撤回成功，横幅仍在


# ---- P2-2：终态互切如实回报 ----

def test_update_status_reports_actual_transition(tmp_path):
    """终态冻结显式回报：真实迁移 updated=True；互切冻结 updated=False
    且返回当前实际状态（调用方据此如实回报，不谎称已更新）。"""
    s = _pstore(tmp_path)
    s.record_delivery(user_id="1", rule_id="a", generation_id="g1")
    d = s.update_status("1", "g1", STATUS_DISMISSED)
    assert d["updated"] is True and d["status"] == STATUS_DISMISSED
    d2 = s.update_status("1", "g1", STATUS_RECALLED)  # dismissed → recalled：冻结
    assert d2["status"] == STATUS_DISMISSED
    assert d2["updated"] is False
    assert s.get_delivery(d["delivery_id"])["status"] == STATUS_DISMISSED


def test_route_recall_after_dismiss_reports_frozen(tmp_path, monkeypatch):
    """运营先 dismiss 再 recall：内容层照常撤回，但如实回报
    delivery_updated=False + current_status=dismissed（终态冻结）。"""
    monkeypatch.setattr(settings, "PROACTIVE_OPT_IN_REQUIRED", False)
    client, eng, gen_store = _client(tmp_path, monkeypatch)
    gid = eng.deliver_candidates(1, [_cand()])[0]["notification_id"]

    client.post("/api/v1/proactive/action",
                json={"user_id": 1, "notification_id": gid, "action": "dismiss"})
    r = client.post("/api/v1/proactive/action",
                    json={"user_id": 1, "notification_id": gid, "action": "recall"})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["generation_status"] == "recalled"    # 内容层已撤回（既成事实）
    assert data["delivery_updated"] is False          # 不谎报
    assert data["current_status"] == STATUS_DISMISSED
    assert eng.store.last_delivery_for_rule(
        1, "exercise_gap")["status"] == STATUS_DISMISSED   # 库里确实没变


# ---- P2-3：一条脏 meta 不废掉该用户全部横幅 ----

def test_pending_deliveries_tolerates_corrupt_meta(tmp_path):
    """meta 损坏 → 该条按 {} 处理并记 warning，其余横幅照常返回。"""
    s = _pstore(tmp_path)
    s.record_delivery(user_id="1", rule_id="a", generation_id="g1",
                      meta={"title": "A"})
    bad = s.record_delivery(user_id="1", rule_id="b", generation_id="g2",
                            meta={"title": "B"})
    conn = sqlite3.connect(s.db_path)
    conn.execute("UPDATE proactive_deliveries SET meta=? WHERE id=?",
                 ("{invalid", bad["delivery_id"]))
    conn.commit()
    conn.close()
    pending = s.pending_deliveries("1", ttl_hours=24)
    assert [p["generation_id"] for p in pending] == ["g1", "g2"]
    assert pending[1]["meta"] == {}


# ---- P3-1：未来日期午餐不凑假 streak ----

def test_lunch_carb_streak_ignores_future_latest(tmp_path):
    """最近一条午餐是未来日期（Java 侧时钟偏差）→ 不触发。

    旧判断 (today - latest).days <= 2 对负天数也成立，会凑出假 streak。
    """
    eng = _fake_engine(tmp_path, provider=FakeProvider(
        meals=[_lunch("2026-10-14"), _lunch("2026-10-15")]))   # 今天 + 明天
    assert eng.evaluate_rules(6, today=TODAY) == []


def test_lunch_carb_streak_ignores_all_future(tmp_path):
    """全部午餐记录都是未来日期 → 同样不触发。"""
    eng = _fake_engine(tmp_path, provider=FakeProvider(
        meals=[_lunch("2026-10-16"), _lunch("2026-10-17")]))
    assert eng.evaluate_rules(6, today=TODAY) == []


# ============================================================
# 6. 提醒与周报分开：当日去重 / 关闭后不再推（docs/213）
# ============================================================

def _now_at(hour, day=14):
    return datetime(2026, 10, day, hour, 0)


def test_today_no_record_fires_only_after_configured_hour(tmp_path):
    eng = _fake_engine(tmp_path, provider=FakeProvider(meals=[]))
    assert eng.evaluate_rules(7, today=TODAY, now=_now_at(19)) == []
    cands = eng.evaluate_rules(7, today=TODAY, now=_now_at(20))
    assert [c.rule_id for c in cands] == ["today_no_record"]
    assert "还没有饮食记录" in cands[0].content
    assert "你没吃" not in cands[0].content
    assert "没吃饭" not in cands[0].content


def test_today_no_record_not_fires_with_record(tmp_path):
    eng = _fake_engine(tmp_path, provider=FakeProvider(
        meals=[_lunch("2026-10-14")]))
    assert eng.evaluate_rules(7, today=TODAY, now=_now_at(21)) == []


def test_today_no_record_not_fires_on_tool_failure(tmp_path):
    """工具失败 ≠ 没记录，不能据此催记录。"""
    eng = _fake_engine(tmp_path, provider=FakeProvider(meals=None))
    assert eng.evaluate_rules(7, today=TODAY, now=_now_at(21)) == []


def test_same_reminder_not_delivered_twice_in_one_day(tmp_path):
    gen_store = _gen_store(tmp_path)
    eng = _fake_engine(tmp_path, recorder=_recorder(gen_store, []))
    first = eng.deliver_candidates(1, [_cand("today_no_record")], today=TODAY)
    assert len(first) == 1
    assert eng.store.delivered_on_date(
        1, "today_no_record", date.today().isoformat()) is True
    # 同一天再次候选：即使 48h 窗口失效，也不得重复
    second = eng.deliver_candidates(1, [_cand("today_no_record")], today=TODAY)
    assert second == []


def test_disabled_rule_never_delivers_again(tmp_path):
    gen_store = _gen_store(tmp_path)
    eng = _fake_engine(tmp_path, recorder=_recorder(gen_store, []))
    eng.store.set_rule_enabled(1, "today_no_record", False)
    # 用一个超出 48h 去重窗口的日期，确认拦截来自"规则已关闭"
    later = eng.deliver_candidates(
        1, [_cand("today_no_record")],
        today=date.today() + timedelta(days=10))
    assert later == []
    assert eng.store.is_rule_enabled(1, "today_no_record") is False
