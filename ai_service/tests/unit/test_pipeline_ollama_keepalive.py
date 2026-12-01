# -*- coding: utf-8 -*-
"""Ollama 调用参数的显存治理回归测试（2026-10-23）。

背景：本机 6G 显存。Ollama 默认 keep_alive=5min，模型推理后仍常驻约 4G，
期间本进程 Stage 0 的 bge-reranker（CrossEncoder 自动上 GPU）predict 触发
原生 SIGSEGV——except Exception 捕不住，直接带走整个服务进程
（docs/11 §7.10）。修复：两条 Ollama 调用链（pipeline_v32.call_ollama 与
llm/router._ollama_chat）默认 keep_alive="0"（推理后立即卸载），并提供
OLLAMA_NUM_GPU 层数限制 knob。这些测试锁住 payload 契约。
"""
import pipeline_v32
import llm.router as llm_router
from config.settings import settings
from llm.router import LLMRouter


def _stub_ollama_post(monkeypatch, target_module):
    captured = {}

    class _Resp:
        status_code = 200

        def json(self):
            return {"message": {"content": "ok"}, "usage": {}}

    def fake_post(url, json=None, headers=None, timeout=None, **kwargs):
        captured["url"] = url
        captured["payload"] = json
        captured["proxies"] = kwargs.get("proxies")
        return _Resp()

    monkeypatch.setattr(target_module.requests, "post", fake_post)
    return captured


_TRACKER = {"total": 0, "calls": 0, "local_calls": 0, "cloud_calls": 0,
            "local_total": 0, "cloud_total": 0}


class TestCallOllamaKeepAlive:
    def test_keep_alive_defaults_to_zero(self, monkeypatch):
        """默认推理后立即卸载，杜绝模型常驻显存与 reranker 抢 GPU。"""
        cap = _stub_ollama_post(monkeypatch, pipeline_v32)
        pipeline_v32.call_ollama("p", "s", "qwen2.5-7b-local", dict(_TRACKER), "t")
        assert cap["payload"]["keep_alive"] == "0"

    def test_keep_alive_configurable(self, monkeypatch):
        monkeypatch.setattr(pipeline_v32, "OLLAMA_KEEP_ALIVE", "300")
        cap = _stub_ollama_post(monkeypatch, pipeline_v32)
        pipeline_v32.call_ollama("p", "s", "qwen2.5-7b-local", dict(_TRACKER), "t")
        assert cap["payload"]["keep_alive"] == "300"

    def test_num_gpu_absent_by_default(self, monkeypatch):
        cap = _stub_ollama_post(monkeypatch, pipeline_v32)
        pipeline_v32.call_ollama("p", "s", "qwen2.5-7b-local", dict(_TRACKER), "t")
        assert "num_gpu" not in cap["payload"]["options"]

    def test_num_gpu_layer_cap_when_configured(self, monkeypatch):
        monkeypatch.setattr(pipeline_v32, "OLLAMA_NUM_GPU", "20")
        cap = _stub_ollama_post(monkeypatch, pipeline_v32)
        pipeline_v32.call_ollama("p", "s", "qwen2.5-7b-local", dict(_TRACKER), "t")
        assert cap["payload"]["options"]["num_gpu"] == 20

    def test_localhost_bypasses_proxy(self, monkeypatch):
        """沙箱/办公网环境代理会拖慢本地 Ollama 长请求（实证 16s 超时被杀），
        localhost 必须显式禁用代理直连。"""
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:61843")
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:61843")
        cap = _stub_ollama_post(monkeypatch, pipeline_v32)
        pipeline_v32.call_ollama("p", "s", "qwen2.5-7b-local", dict(_TRACKER), "t")
        assert cap["proxies"] == {"http": None, "https": None}


class TestRouterOllamaKeepAlive:
    def _chat(self, monkeypatch):
        router = LLMRouter()
        monkeypatch.setattr(router, "_ollama_check", lambda: True)
        monkeypatch.setattr("llm.router.clamp_timeout", lambda *a, **k: 60)
        cap = _stub_ollama_post(monkeypatch, llm_router)
        router._ollama_chat([{"role": "user", "content": "hi"}])
        return cap

    def test_router_payload_has_keep_alive(self, monkeypatch):
        """聊天链路用短驻留档（120s），不是流水线的 0——否则每次聊天
        冷启动重载模型，端到端预算内必超时。
        注意：Ollama 的 keep_alive 是 Go duration，非零值必须带单位（"0"除外），
        裸 "120" 会 400 time: missing unit in duration（2026-10-23 实证）。"""
        cap = self._chat(monkeypatch)
        assert cap["payload"]["keep_alive"] == settings.OLLAMA_CHAT_KEEP_ALIVE
        assert settings.OLLAMA_CHAT_KEEP_ALIVE == "120s"

    def test_router_localhost_bypasses_proxy(self, monkeypatch):
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:61843")
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:61843")
        cap = self._chat(monkeypatch)
        assert cap["proxies"] == {"http": None, "https": None}

    def test_router_num_gpu_when_configured(self, monkeypatch):
        monkeypatch.setattr(settings, "OLLAMA_NUM_GPU", "16")
        cap = self._chat(monkeypatch)
        assert cap["payload"]["options"]["num_gpu"] == 16

    def test_settings_defaults_exist(self):
        assert settings.OLLAMA_KEEP_ALIVE == "0"           # 流水线：即卸载
        assert settings.OLLAMA_CHAT_KEEP_ALIVE == "120s"   # 聊天：短驻留（带单位）
        assert settings.OLLAMA_NUM_GPU == ""
        assert settings.RERANKER_DEVICE == ""


class TestLocalDirectProxies:
    """本地地址显式禁用代理；远程不干预。"""

    def test_localhost_variants(self):
        from utils.network import local_direct_proxies
        for url in ("http://localhost:11434", "http://127.0.0.1:11434",
                    "http://127.0.0.1:8002/api", "http://[::1]:11434"):
            assert local_direct_proxies(url) == {"http": None, "https": None}, url

    def test_remote_returns_none(self):
        from utils.network import local_direct_proxies
        for url in ("https://api.deepseek.com/v1", "http://192.168.1.10:11434",
                    "https://eutils.ncbi.nlm.nih.gov/x"):
            assert local_direct_proxies(url) is None, url

    def test_malformed_url_returns_none(self):
        from utils.network import local_direct_proxies
        assert local_direct_proxies("not a url") is None
