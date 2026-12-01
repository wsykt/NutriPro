# -*- coding: utf-8 -*-
"""索引启动预热与就绪检查（P05，docs/282）的防回归测试。

钉死四条契约：
1. 持久索引判据 = 向量段有 ``max_seq_id`` 行 **且** 有 ``index_metadata.pickle``；
   只看 ``max_seq_id`` 会把仍靠 WAL 回放的集合误判成可用索引。
2. 非 ASCII 路径导致的硬故障（``Error loading hnsw index``）在预热阶段就暴露，
   活跃集合加载失败 → ``/ready`` 503，而不是等检索时才发现。
3. 预热只查询、不写入；有 WAL backlog 的集合要连续两次 top-1 一致才算稳定。
4. 运行时集合失败登记后 ``/ready`` 立即降级，恢复可查后撤销登记；
   "结果为空"与"取不到"的区分仍由 retrieval_contract 决定，不在这里改。
"""
import os
import sqlite3
import sys
import types

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from config.settings import settings  # noqa: E402
from services import index_readiness as ir  # noqa: E402
from services.index_readiness import (  # noqa: E402
    ACTIVE_COLLECTIONS,
    IndexReadiness,
    classify_chroma,
    decide_status,
)


# ----------------------------------------------------------------------
# 桩
# ----------------------------------------------------------------------

class _StubCollection:
    """只实现预热用到的 count/get/query，不碰真实 Chroma。"""

    def __init__(self, count=3, fail=None, tops=None):
        self._count = count
        self._fail = fail
        self._tops = list(tops or [])
        self.queries = 0

    def count(self):
        if self._fail:
            raise RuntimeError(self._fail)
        return self._count

    def get(self, limit=1, include=None):
        if self._fail:
            raise RuntimeError(self._fail)
        return {"embeddings": [[0.1, 0.2, 0.3]]}

    def query(self, **kwargs):
        if self._fail:
            raise RuntimeError(self._fail)
        self.queries += 1
        if self._tops:
            idx = min(self.queries - 1, len(self._tops) - 1)
            top = self._tops[idx]
        else:
            top = "doc-a"
        return {"ids": [[top]]}


def _stub_retriever(collections):
    return types.SimpleNamespace(collections=collections)


def _classification(**overrides):
    """构造 classify_chroma 的返回：默认全部 active、无 backlog。"""
    cols = {}
    for name in ACTIVE_COLLECTIONS:
        cols[name] = {
            "active": True,
            "classification": "persistent",
            "persistent": True,
            "max_seq_id": 10,
            "index_metadata_pickle": True,
            "wal_vector_backlog": 0,
            "rows": 3,
        }
    for name, patch in overrides.items():
        cols.setdefault(name, {"active": True}).update(patch)
    return {"path": "C:/tmp/chroma", "path_ascii": True, "collections": cols}


@pytest.fixture()
def fast_settings(monkeypatch):
    """预热不等 2 秒、不重试，测试才跑得快。"""
    monkeypatch.setattr(type(settings), "INDEX_WARMUP_SETTLE_SECONDS", 0.0)
    monkeypatch.setattr(type(settings), "INDEX_WARMUP_TIMEOUT_SECONDS", 2.0)
    monkeypatch.setattr(type(settings), "INDEX_WARMUP_ENABLED", True)
    monkeypatch.setattr(type(settings), "INDEX_REQUIRE_ALL_COLLECTIONS", True)
    monkeypatch.setattr(type(settings), "INDEX_READINESS_FAIL_FAST", False)


# ----------------------------------------------------------------------
# 1) 持久索引分类
# ----------------------------------------------------------------------

def test_classify_chroma_persistent_vs_wal_only(tmp_path):
    db_dir = tmp_path / "chroma"
    db_dir.mkdir()
    db = db_dir / "chroma.sqlite3"
    conn = sqlite3.connect(str(db))
    try:
        conn.executescript(
            """
            CREATE TABLE collections (id TEXT, name TEXT);
            CREATE TABLE segments (id TEXT, type TEXT, collection TEXT);
            CREATE TABLE max_seq_id (segment_id TEXT, seq_id INTEGER);
            CREATE TABLE embeddings (segment_id TEXT);
            CREATE TABLE embeddings_queue (topic TEXT, seq_id INTEGER, vector BLOB);
            """
        )
        conn.execute("INSERT INTO collections VALUES ('c1', 'kb_food')")
        conn.execute("INSERT INTO collections VALUES ('c2', 'kb_guide')")
        # c1：持久索引（向量段 s1 + 元数据段 s2），有 max_seq_id
        conn.execute("INSERT INTO segments VALUES ('s1', 'urn:chroma:segment/vector/hnsw-local-persisted', 'c1')")
        conn.execute("INSERT INTO segments VALUES ('s2', 'urn:chroma:segment/metadata/sqlite', 'c1')")
        conn.execute("INSERT INTO max_seq_id VALUES ('s1', 10)")
        # c2：WAL-only（向量段 s3，无 max_seq_id）
        conn.execute("INSERT INTO segments VALUES ('s3', 'urn:chroma:segment/vector/hnsw-local-persisted', 'c2')")
        conn.execute("INSERT INTO segments VALUES ('s4', 'urn:chroma:segment/metadata/sqlite', 'c2')")
        # 未落盘向量：c1 两条带向量（seq 11/12）、一条无向量；c2 一条
        conn.execute("INSERT INTO embeddings_queue VALUES ('persistent://default/default/c1', 11, ?)", (b"\x00",))
        conn.execute("INSERT INTO embeddings_queue VALUES ('persistent://default/default/c1', 12, ?)", (b"\x00\x01",))
        conn.execute("INSERT INTO embeddings_queue VALUES ('persistent://default/default/c1', 13, NULL)")
        conn.execute("INSERT INTO embeddings_queue VALUES ('persistent://default/default/c2', 5, ?)", (b"\x00",))
        conn.executemany("INSERT INTO embeddings VALUES (?)", [("s2",), ("s2",)])
        conn.commit()
    finally:
        conn.close()

    # 只有 s1 的段目录里有 index_metadata.pickle
    (db_dir / "s1").mkdir()
    (db_dir / "s1" / "index_metadata.pickle").write_bytes(b"pickle")
    (db_dir / "s2").mkdir()
    (db_dir / "s3").mkdir()

    out = classify_chroma(str(db_dir))
    assert "error" not in out
    food = out["collections"]["kb_food"]
    guide = out["collections"]["kb_guide"]
    # 判据必须同时满足 max_seq_id + pickle
    assert food["persistent"] is True and food["classification"] == "persistent"
    assert food["max_seq_id"] == 10
    assert food["wal_vector_backlog"] == 2   # 无向量的 seq 13 不计
    assert food["rows"] == 2
    assert guide["persistent"] is False and guide["classification"] == "wal_only"
    assert guide["max_seq_id"] is None
    assert guide["wal_vector_backlog"] == 1


def test_classify_chroma_missing_db_is_error_not_healthy(tmp_path):
    out = classify_chroma(str(tmp_path / "nope"))
    assert out["error"] and out["collections"] == {}


# ----------------------------------------------------------------------
# 2) 状态推导（纯函数）
# ----------------------------------------------------------------------

def test_decide_status_hard_failure_requires_all():
    cols = {"kb_food": {"active": True, "loaded": False}}
    d = decide_status(cols, require_all=True)
    assert d["status"] == "failed" and d["ready"] is False
    assert d["failed"] == ["kb_food"]


def test_decide_status_hard_failure_can_degrade():
    cols = {"kb_food": {"active": True, "loaded": False}}
    d = decide_status(cols, require_all=False)
    assert d["status"] == "degraded" and d["ready"] is True
    assert "kb_food" in d["degraded"]
    assert d["failed"] == ["kb_food"]


def test_decide_status_inactive_failure_only_degrades():
    """kb_staging/kb_v5 不参与检索，加载失败不应把就绪打成 503。"""
    cols = {"kb_staging": {"active": False, "loaded": False}}
    d = decide_status(cols, require_all=True)
    assert d["status"] == "degraded" and d["ready"] is True


def test_decide_status_unstable_wal_collection_degrades():
    d = decide_status({"kb_templates": {"active": True, "loaded": True, "warmup": "unstable"}},
                      require_all=True)
    assert d["status"] == "degraded" and d["ready"] is True
    assert d["unstable"] == ["kb_templates"]


# ----------------------------------------------------------------------
# 3) 预热
# ----------------------------------------------------------------------

def test_warmup_probes_every_collection(fast_settings, monkeypatch):
    monkeypatch.setattr(ir, "classify_chroma", lambda path: _classification())
    retriever = _stub_retriever({
        "kb_food": _StubCollection(),
        "kb_templates": _StubCollection(tops=["a", "a"]),
    })
    idx = IndexReadiness()

    state = idx.warmup(retriever)

    assert state["status"] == "ok" and state["ready"] is True
    assert state["warmup"]["ran"] is True
    assert set(state["warmup"]["warmed"]) == {"kb_food", "kb_templates"}
    assert state["collections"]["kb_food"]["loaded"] is True
    assert idx.http_status() == 200


def test_warmup_waits_for_wal_replay_to_settle(fast_settings, monkeypatch):
    """有 WAL backlog 的集合要求连续两次 top-1 一致，首查抖一次不算就绪。"""
    monkeypatch.setattr(ir, "classify_chroma", lambda path: _classification())
    monkeypatch.setattr(ir.time, "sleep", lambda _s: None)  # 只跳过退避，不跳过计数
    wal_col = _StubCollection(tops=["q-0.446969", "q-0.461401", "q-0.461401"])
    retriever = _stub_retriever({"kb_templates": wal_col})
    monkeypatch.setattr(
        ir, "classify_chroma",
        lambda path: _classification(kb_templates={"wal_vector_backlog": 444}),
    )
    idx = IndexReadiness()

    state = idx.warmup(retriever)

    entry = state["collections"]["kb_templates"]
    assert entry["warmup"] == "stable"
    assert entry["warmup_attempts"] == 3
    assert wal_col.queries == 3
    assert state["status"] == "ok"


def test_warmup_hard_failure_exposes_503(fast_settings, monkeypatch):
    """非 ASCII 路径的典型故障：加载即抛 hnsw index 错 → 就绪 503。"""
    monkeypatch.setattr(ir, "classify_chroma", lambda path: _classification())
    boom = "Error constructing hnsw segment reader: Error loading hnsw index"
    retriever = _stub_retriever({"kb_food": _StubCollection(fail=boom)})
    idx = IndexReadiness()

    state = idx.warmup(retriever)

    assert state["status"] == "failed" and state["ready"] is False
    assert state["failed_collections"] == ["kb_food"]
    assert "docs/282" in state["collections"]["kb_food"]["error"]
    assert idx.http_status() == 503


def test_warmup_hard_failure_can_fail_fast(fast_settings, monkeypatch):
    monkeypatch.setattr(ir, "classify_chroma", lambda path: _classification())
    monkeypatch.setattr(type(settings), "INDEX_READINESS_FAIL_FAST", True)
    retriever = _stub_retriever({"kb_food": _StubCollection(fail="Error loading hnsw index")})
    idx = IndexReadiness()

    with pytest.raises(RuntimeError):
        idx.warmup(retriever)


def test_warmup_disabled_only_probes(fast_settings, monkeypatch):
    """INDEX_WARMUP_ENABLED=false 是回退开关：只做加载检查，不跑预热查询。"""
    monkeypatch.setattr(type(settings), "INDEX_WARMUP_ENABLED", False)
    monkeypatch.setattr(ir, "classify_chroma", lambda path: _classification())
    col = _StubCollection()
    idx = IndexReadiness()

    state = idx.warmup(_stub_retriever({"kb_food": col}))

    assert col.queries == 0
    assert state["collections"]["kb_food"]["warmup"] == "skipped"
    assert state["status"] == "ok"


# ----------------------------------------------------------------------
# 4) 运行时登记与恢复
# ----------------------------------------------------------------------

def test_runtime_error_degrades_and_clears(fast_settings, monkeypatch):
    monkeypatch.setattr(ir, "classify_chroma", lambda path: _classification())
    idx = IndexReadiness()
    idx.warmup(_stub_retriever({"kb_food": _StubCollection()}))

    idx.record_runtime_error("kb_guide", "OperationalError: database is locked")
    state = idx.get_state()
    assert state["status"] == "degraded" and state["ready"] is True
    assert "kb_guide" in state["degraded_collections"]
    assert state["collections"]["kb_guide"]["runtime_error"]["error"]

    idx.clear_runtime_error("kb_guide")
    state = idx.get_state()
    assert state["status"] == "ok"
    assert "kb_guide" not in state["degraded_collections"]
    assert "kb_guide" not in state["collections"] or \
        state["collections"]["kb_guide"]["runtime_error"] is None


def test_state_before_warmup_is_not_ready():
    idx = IndexReadiness()
    state = idx.get_state()
    assert state["status"] == "pending" and state["ready"] is False
    assert idx.http_status() == 503


def test_warmup_crash_is_unknown_not_ready():
    idx = IndexReadiness()
    idx.mark_warmup_failed("MemoryError: boom")
    state = idx.get_state()
    assert state["status"] == "unknown" and state["ready"] is False
    assert "boom" in state["error"]
    assert idx.http_status() == 503
