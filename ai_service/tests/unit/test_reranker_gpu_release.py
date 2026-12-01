# -*- coding: utf-8 -*-
"""reranker 用后让出 GPU 的回归测试（2026-10-23）。

背景：6G 显存机器上，reranker 常驻 GPU 期间 Ollama llama-server 加载
7B（权重 ~4.7G + KV cache）合计 ~6.8G 超限 → 原生崩溃：
  - reranker 侧 predict SIGSEGV（except 捕不住，带走整个服务进程）；
  - llama-server 侧 exit status 0xc0000409（栈缓冲区溢出，本次实证）。
修复：rerank 推理后（含异常路径）把模型挪回 CPU 并清 CUDA 缓存。
注意 sentence_transformers 6.1 的 predict 每次会自搬回 self.device，
故无需"用前搬运"。
"""
import sys
import types

import pytest

from vector.reranker import LocalReranker


class _FakeCuda:
    def __init__(self):
        self.emptied = 0

    def is_available(self):
        return True

    def empty_cache(self):
        self.emptied += 1


class _FakeTorch(types.SimpleNamespace):
    def __init__(self):
        super().__init__()
        self.cuda = _FakeCuda()


class _FakeCrossEncoder:
    """记录 to() 调用；predict 可按脚本抛错。"""

    def __init__(self, fail_times=0):
        self.to_calls = []
        self.device = "cuda:0"
        self._fail_times = fail_times
        self._calls = 0

    def to(self, device):
        self.to_calls.append(str(device))
        return self

    def predict(self, pairs):
        self._calls += 1
        if self._calls <= self._fail_times:
            raise RuntimeError("cuda oom simulated")
        return [float(i) for i in range(len(pairs))]


def _make_reranker(monkeypatch, fail_times=0, device="cuda:0"):
    r = LocalReranker()
    fake = _FakeCrossEncoder(fail_times=fail_times)
    # 真实 _load 会同时写 self._model；桩替换 _load 时需手动补齐，
    # 否则 _release_gpu 拿到 None 会静默跳过（except 兜底）
    monkeypatch.setattr(r, "_load", lambda: fake)
    r._model = fake
    monkeypatch.setattr(r, "_device", device)
    monkeypatch.setattr(LocalReranker, "available", property(lambda self: True))
    fake_torch = _FakeTorch()
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    return r, fake, fake_torch


_RESULTS = [{"content": "a"}, {"content": "b"}]


class TestReleaseGpu:
    def test_releases_gpu_after_predict(self, monkeypatch):
        r, fake, ft = _make_reranker(monkeypatch)
        out = r.rerank("query", list(_RESULTS))
        assert len(out) == 2 and "rerank_score" in out[0]
        assert "cpu" in fake.to_calls, "推理后必须把模型挪回 CPU"
        assert ft.cuda.emptied >= 1, "推理后必须清 CUDA 缓存"

    def test_releases_gpu_on_failure_path(self, monkeypatch):
        """推理异常走降级时也要释放（finally）——崩溃常发生在资源紧张时。"""
        r, fake, ft = _make_reranker(monkeypatch, fail_times=99)
        out = r.rerank("query", list(_RESULTS))
        assert out == _RESULTS, "推理失败应原样返回降级"
        assert "cpu" in fake.to_calls and ft.cuda.emptied >= 1

    def test_cpu_device_is_noop(self, monkeypatch):
        """RERANKER_DEVICE=cpu 时本来就不占 GPU，不应触发搬运/清缓存。"""
        r, fake, ft = _make_reranker(monkeypatch, device="cpu")
        r.rerank("query", list(_RESULTS))
        assert fake.to_calls == [] and ft.cuda.emptied == 0

    def test_rerank_still_works_after_release(self, monkeypatch):
        """让出 GPU 后下一次推理照常工作（predict 会自搬回设备）。"""
        r, fake, ft = _make_reranker(monkeypatch)
        r.rerank("q", list(_RESULTS))
        r.rerank("q", list(_RESULTS))
        assert fake._calls == 2
