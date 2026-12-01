# -*- coding: utf-8 -*-
"""记忆 V2.2 惰性归并单元测试（2026-10-16）。

纪律：一律落临时库，**绝不**污染真实 data/memories.db。
覆盖：阈值守门、安全关键类型绝不归并、非安全类先写摘要再退休、
LLM 不可用退化拼接、maybe_consolidate 阈值守门返回语义。
"""
import pytest


@pytest.fixture
def mem_store(tmp_path, monkeypatch):
    """把 memory.store.memory_store 重定向到临时库。"""
    from memory.store import MemoryStore
    import memory.store as store_mod
    ms = MemoryStore(db_path=str(tmp_path / "mem_consol_test.db"))
    monkeypatch.setattr(store_mod, "memory_store", ms)
    return ms


def _add(ms, user, contents, kind):
    return [ms.add(user, c, kind) for c in contents]


def test_should_consolidate_threshold_guard(mem_store):
    from memory.consolidation import should_consolidate
    # 阈值=2：<=2 不触发，>2 触发
    _add(mem_store, "u1", ["口味偏辣", "口味偏甜"], "preference")
    assert should_consolidate("u1", threshold=2) is False
    mem_store.add("u1", "口味偏油", "preference")
    assert should_consolidate("u1", threshold=2) is True
    # 非 int/空 user_id 直接 False
    assert should_consolidate(None, threshold=2) is False
    assert should_consolidate(0, threshold=2) is False


def test_safe_kinds_never_merged(mem_store):
    """过敏/忌口（constraint/health）绝不参与自动归并。"""
    from memory.consolidation import consolidate_user
    _add(mem_store, "uS",
         ["对花生过敏", "对芒果过敏", "对鸡蛋过敏", "对牛奶过敏", "对海鲜过敏"],
         "constraint")
    # 5 条 > 阈值 2，should_consolidate 应触发；但 constraint 全部排除
    res = consolidate_user("uS", summarizer=lambda t, c: "X", threshold=2)
    assert res["created"] == 0
    assert res["retired"] == 0
    # 全部仍为 active，未丢失
    assert len(mem_store.list("uS", status="active", limit=50)) == 5


def test_consolidate_merges_preferences(mem_store):
    """非安全类按主题聚类：先写摘要、再退休原件。"""
    from memory.consolidation import consolidate_user
    _add(mem_store, "uM", ["口味偏辣", "口味偏甜", "口味偏油"], "preference")
    res = consolidate_user("uM", summarizer=lambda t, c: "统一口味偏好摘要",
                           threshold=2)
    assert res["clusters_merged"] == 1
    assert res["created"] == 1
    assert res["retired"] == 3
    # 新增摘要记忆落库且来源标记为 consolidation
    actives = mem_store.list("uM", status="active", limit=50)
    assert len(actives) == 1
    assert actives[0]["source"] == "consolidation"
    assert actives[0]["content"] == "统一口味偏好摘要"


def test_fallback_when_llm_unavailable(mem_store):
    """summarizer=None 时退化到确定性拼接（不触发网络）。"""
    from memory.consolidation import consolidate_user
    _add(mem_store, "uF", ["口味偏辣", "口味偏甜", "口味偏油"], "preference")
    res = consolidate_user("uF", summarizer=None, threshold=2)
    assert res["created"] == 1
    summary = mem_store.list("uF", status="active", limit=50)[0]["content"]
    assert summary.startswith("饮食偏好：")
    assert "口味偏辣" in summary and "口味偏甜" in summary


def test_consolidate_under_threshold_skips(mem_store):
    from memory.consolidation import consolidate_user
    _add(mem_store, "uU", ["口味偏辣", "口味偏甜"], "preference")
    res = consolidate_user("uU", summarizer=lambda t, c: "X", threshold=2)
    assert res.get("skipped") is True
    assert res.get("reason") == "under_threshold"


def test_maybe_consolidate_returns_empty_under_threshold(mem_store):
    from memory.consolidation import maybe_consolidate
    _add(mem_store, "uE", ["口味偏辣", "口味偏甜"], "preference")
    assert maybe_consolidate("uE", summarizer=lambda t, c: "X") == {}


def test_maybe_consolidate_returns_stats_over_threshold(mem_store):
    from memory.consolidation import maybe_consolidate
    _add(mem_store, "uO", ["口味偏辣", "口味偏甜", "口味偏油"], "preference")
    stats = maybe_consolidate("uO", summarizer=lambda t, c: "摘要", threshold=2)
    assert isinstance(stats, dict)
    assert stats.get("clusters_merged", 0) >= 1
