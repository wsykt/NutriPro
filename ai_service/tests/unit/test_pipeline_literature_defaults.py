# -*- coding: utf-8 -*-
"""联网文献检索链路的回归测试（2026-10-23）。

背景：实证复跑母稿流水线（POST /api/v1/articles/mother-draft）发现
"联网新文献：0篇（来源：全部网络不可达）"——一度以为是网络问题，
实测四源（PubMed/Europe-PMC/Crossref）全部可达。真实病因：
HTTP 入口不传 keywords 时 pubmed_keywords=[]，Stage 0.5 的 for 循环
一次都不执行，而汇总日志把"没检索"误报成"全部网络不可达"。
修复：默认关键词映射提为模块级 DEFAULT_KEYWORDS_BY_GROUP（CLI 与
HTTP 单一事实源），run_pipeline 空关键词兜底；_fetch_json 加
(连接,读取)超时元组 + 重试 + 代理失效回退直连。
这些测试锁住上述行为，防止回归。
"""
import pytest

import pipeline_v32


# ======================== 默认关键词兜底 ========================

class TestResolvePubmedKeywords:
    def test_empty_keywords_falls_back_to_group_defaults(self):
        kws, used_default = pipeline_v32.resolve_pubmed_keywords("老年人", [])
        assert used_default is True
        assert kws == pipeline_v32.DEFAULT_KEYWORDS_BY_GROUP["老年人"]

    def test_custom_keywords_pass_through(self):
        kws, used_default = pipeline_v32.resolve_pubmed_keywords("老年人", ["custom kw"])
        assert used_default is False
        assert kws == ["custom kw"]

    def test_unknown_group_falls_back_to_general(self):
        kws, used_default = pipeline_v32.resolve_pubmed_keywords("未知人群", None)
        assert used_default is True
        assert kws == pipeline_v32.DEFAULT_KEYWORDS_BY_GROUP["普通人"]

    def test_defaults_cover_all_six_crowds(self):
        for group in ["普通人", "健身用户", "孕妇", "青少年", "老年人", "糖尿病患者"]:
            assert pipeline_v32.DEFAULT_KEYWORDS_BY_GROUP.get(group), f"{group} 缺默认关键词"


class TestRunPipelineKeywordFallback:
    """run_pipeline 空关键词时必须按人群走默认映射（HTTP 入口回归点）。"""

    def _run_with_stub(self, monkeypatch, group, keywords):
        captured = {}

        def fake_search(keyword, max_results=3, exclude_ids=None, **kwargs):
            captured.setdefault("keywords", []).append(keyword)
            return [], ""

        monkeypatch.setattr(pipeline_v32, "check_ollama", lambda: (False, None))
        monkeypatch.setattr(pipeline_v32, "retrieve_from_kb", lambda *a, **k: [])
        monkeypatch.setattr(pipeline_v32, "gate3_kb_preprocess",
                            lambda cards, group: ([], {"original": 0, "after_dedup": 0,
                                                       "after_screen": 0, "dropped": []}))
        monkeypatch.setattr(pipeline_v32, "gate2_topic_filter", lambda mats, group, **kwargs: ([], []))
        monkeypatch.setattr(pipeline_v32, "search_literature_online", fake_search)
        # Stage 1 直接返回失败，让 run_pipeline 在 Stage 0.5 之后尽快退出
        monkeypatch.setattr(pipeline_v32, "gate4_regenerate_framework",
                            lambda *a, **k: (None, "stub-stop"))
        with pytest.raises(ValueError, match="evidence_unavailable_before_model_call"):
            pipeline_v32.run_pipeline(group, group, "测试主题", keywords)
        return captured

    def test_http_entry_without_keywords_uses_defaults(self, monkeypatch):
        cap = self._run_with_stub(monkeypatch, "老年人", [])
        assert cap["keywords"] == pipeline_v32.DEFAULT_KEYWORDS_BY_GROUP["老年人"]

    def test_explicit_keywords_win_over_defaults(self, monkeypatch):
        cap = self._run_with_stub(monkeypatch, "老年人", ["kw1", "kw2"])
        assert cap["keywords"] == ["kw1", "kw2"]

    def test_unknown_group_uses_general_defaults(self, monkeypatch):
        cap = self._run_with_stub(monkeypatch, "未知人群", None)
        assert cap["keywords"] == pipeline_v32.DEFAULT_KEYWORDS_BY_GROUP["普通人"]


# ======================== _fetch_json 健壮性 ========================

class _FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {"ok": True}

    def json(self):
        return self._payload


class _FakeSession:
    """记录 trust_env 与调用次数，按脚本化队列返回/抛错。"""

    def __init__(self, script):
        self._script = script  # list of _FakeResponse / Exception
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append({"url": url, "params": params, "timeout": timeout,
                           "trust_env": self.trust_env})
        item = self._script.pop(0) if self._script else _FakeResponse()
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def no_proxy_env(monkeypatch):
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(var, raising=False)


class TestFetchJson:
    def test_success_single_call(self, monkeypatch, no_proxy_env):
        session = _FakeSession([_FakeResponse(200, {"data": 1})])
        monkeypatch.setattr(pipeline_v32.requests, "Session", lambda: session)
        data, err = pipeline_v32._fetch_json("https://example.com", {"q": "x"})
        assert err is None and data == {"data": 1}
        assert len(session.calls) == 1

    def test_timeout_is_connect_read_tuple(self, monkeypatch, no_proxy_env):
        session = _FakeSession([_FakeResponse()])
        monkeypatch.setattr(pipeline_v32.requests, "Session", lambda: session)
        pipeline_v32._fetch_json("https://example.com", {})
        conn, read = session.calls[0]["timeout"]
        assert conn == 5 and read >= 12, "境外源读取慢，读取超时不能还是 10s"

    def test_non_200_returns_error(self, monkeypatch, no_proxy_env):
        session = _FakeSession([_FakeResponse(429, {"m": "rate"})])
        monkeypatch.setattr(pipeline_v32.requests, "Session", lambda: session)
        data, err = pipeline_v32._fetch_json("https://example.com", {})
        assert data is None and "429" in err
        assert len(session.calls) == 1, "HTTP 错误码重试无意义，应立即返回"

    def test_proxy_failure_falls_back_to_direct(self, monkeypatch):
        """配了环境代理但代理已死 → 自动回退直连（沙箱/办公网场景）。"""
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
        session = _FakeSession([ConnectionError("proxy dead"),
                                _FakeResponse(200, {"data": 2})])
        monkeypatch.setattr(pipeline_v32.requests, "Session", lambda: session)
        data, err = pipeline_v32._fetch_json("https://example.com", {})
        assert err is None and data == {"data": 2}
        assert [c["trust_env"] for c in session.calls] == [True, False], \
            "代理失败后必须切 trust_env=False 直连重试"

    def test_no_proxy_env_does_not_double_attempt(self, monkeypatch, no_proxy_env):
        """没配代理时两条路径等价，不允许白等一轮直连。"""
        session = _FakeSession([ConnectionError("boom")] * 4)
        monkeypatch.setattr(pipeline_v32.requests, "Session", lambda: session)
        data, err = pipeline_v32._fetch_json("https://example.com", {})
        assert data is None and "boom" in err
        assert len(session.calls) == 2, "无代理时应只重试一次（2 次尝试），不做直连回退"
        assert all(c["trust_env"] for c in session.calls)

    def test_total_failure_returns_last_error(self, monkeypatch):
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        session = _FakeSession([ConnectionError("e1"), ConnectionError("e2")] * 2)
        monkeypatch.setattr(pipeline_v32.requests, "Session", lambda: session)
        data, err = pipeline_v32._fetch_json("https://example.com", {})
        assert data is None and err
