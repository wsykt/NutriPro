# -*- coding: utf-8 -*-
"""可观测（trace）单元测试。

覆盖四条契约：
1. 写入→查询闭环（含 upsert 补充字段）；
2. 聚合指标正确（错误率 / 护栏拦截率 / 延迟分位 / token 合计）；
3. 保留期清理生效；
4. 请求级字段隔离（contextvars 不跨请求串台）。
"""

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from observability.trace import TraceStore, _percentile  # noqa: E402


@pytest.fixture()
def store(tmp_path):
    s = TraceStore(db_path=str(tmp_path / "trace.db"), enabled=True, retention_days=30)
    yield s
    s.shutdown()


def _drain(store):
    """等待异步写入排空。"""
    store.flush()
    time.sleep(0.05)


# ----------------------------------------------------------------------
# 写入 / 查询
# ----------------------------------------------------------------------

def test_record_and_fetch(store):
    store.record("t1", method="POST", path="/api/v1/chat", status=200, elapsed_ms=120,
                 route="C_direct_stream", provider="deepseek", cloud_tokens=812)
    _drain(store)

    row = store.fetch("t1")
    assert row is not None
    assert row["path"] == "/api/v1/chat"
    assert row["status"] == 200
    assert row["cloud_tokens"] == 812
    assert row["route"] == "C_direct_stream"


def test_upsert_merges_fields(store):
    """同一 trace 分两次补充字段（中间件先写、业务后补），不应互相覆盖。"""
    store.record("t2", method="POST", path="/api/v1/chat", status=200)
    store.record("t2", route="C_report_direct_stream", guard_decision="warn", guard_blocked=False)
    _drain(store)

    row = store.fetch("t2")
    assert row["path"] == "/api/v1/chat", "先写字段不应被覆盖"
    assert row["route"] == "C_report_direct_stream"
    assert row["guard_decision"] == "warn"
    assert row["guard_blocked"] == 0


def test_struct_fields_serialized(store):
    store.record("t3", path="/api/v1/retrieve", retrieved_ids=["doc-1", "doc-2"],
                 meta={"k": "v"})
    _drain(store)

    row = store.fetch("t3")
    assert "doc-1" in row["retrieved_ids"]
    assert '"k"' in row["meta"]


def test_recent_and_path_filter(store):
    store.record("a", path="/api/v1/chat", status=200)
    store.record("b", path="/api/v1/knowledge/ingest", status=200)
    _drain(store)

    assert len(store.recent(limit=10)) == 2
    filtered = store.recent(limit=10, path_like="/api/v1/chat")
    assert len(filtered) == 1
    assert filtered[0]["path"] == "/api/v1/chat"


def test_fetch_missing_returns_none(store):
    assert store.fetch("not-exist") is None


# ----------------------------------------------------------------------
# 聚合指标
# ----------------------------------------------------------------------

def test_stats_aggregation(store):
    store.record("s1", path="/api/v1/chat", status=200, elapsed_ms=100,
                 cloud_tokens=100, local_tokens=0, guard_decision="allow", guard_blocked=False)
    store.record("s2", path="/api/v1/chat", status=200, elapsed_ms=300,
                 cloud_tokens=200, local_tokens=50, guard_decision="block", guard_blocked=True)
    store.record("s3", path="/api/v1/chat", status=500, elapsed_ms=50,
                 cloud_tokens=0, local_tokens=0, guard_decision="allow", guard_blocked=False)
    _drain(store)

    stats = store.stats(since_hours=1)
    assert stats["total"] == 3
    assert stats["errors"] == 1
    assert stats["error_rate"] == pytest.approx(1 / 3, abs=0.01)
    assert stats["guard_checked"] == 3
    assert stats["guard_blocked"] == 1
    assert stats["guard_block_rate"] == pytest.approx(1 / 3, abs=0.01)
    assert stats["cloud_tokens"] == 300
    assert stats["local_tokens"] == 50
    assert stats["latency_ms"]["p50"] == 100
    assert stats["latency_ms"]["max"] == 300
    assert stats["by_route"][0]["route"] == "unknown"


def test_percentile_interpolation():
    values = [10, 20, 30, 40]
    assert _percentile(values, 50) == 25
    assert _percentile(values, 0) == 10
    assert _percentile(values, 100) == 40
    assert _percentile([], 95) == 0
    assert _percentile([7], 95) == 7


# ----------------------------------------------------------------------
# 保留期清理
# ----------------------------------------------------------------------

def test_cleanup_removes_expired(tmp_path):
    store = TraceStore(db_path=str(tmp_path / "t.db"), enabled=True, retention_days=7)
    store._ensure_schema()
    # 手工插入一条 30 天前的记录
    from datetime import datetime, timedelta
    old_ts = (datetime.now() - timedelta(days=30)).isoformat()
    conn = store._connect()
    conn.execute("INSERT INTO traces (trace_id, ts, path) VALUES (?, ?, ?)",
                 ("old", old_ts, "/api/v1/chat"))
    conn.commit()
    conn.close()

    store._cleanup_old()
    assert store.fetch("old") is None
    store.shutdown()


def test_disabled_store_is_noop(tmp_path):
    store = TraceStore(db_path=str(tmp_path / "t.db"), enabled=False)
    store.record("x", path="/api/v1/chat")
    store.flush()
    assert store.fetch("x") is None
    store.shutdown()


# ----------------------------------------------------------------------
# 请求级隔离
# ----------------------------------------------------------------------

def test_request_context_isolation():
    """两个并发上下文互不污染（原 token 统计用全局变量，会串台）。"""
    from observability import trace as trace_mod

    calls = []

    def worker(trace_id, route):
        trace_mod.start_trace(trace_id)
        trace_mod.add_trace_fields(route=route)
        calls.append((trace_id, trace_mod.current_trace_id(), trace_mod._current_trace_fields.get().copy()))
        trace_mod.end_trace()

    import threading
    threads = [
        threading.Thread(target=worker, args=("ta", "route_a")),
        threading.Thread(target=worker, args=("tb", "route_b")),
        threading.Thread(target=worker, args=("tc", "route_c")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(calls) == 3
    for trace_id, current, bucket in calls:
        assert current == trace_id, "trace_id 不应跨线程串台"
        assert bucket["route"] == {"ta": "route_a", "tb": "route_b", "tc": "route_c"}[trace_id]
