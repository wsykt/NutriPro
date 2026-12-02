"""本地 bge-reranker 交叉编码重排序

在 BM25 + 向量混合检索（RRF 融合）之后，用交叉编码器对候选集做精排，
提升检索结果相关性排序质量。纯本地推理（sentence_transformers.CrossEncoder），
模型缺失 / 加载失败 / 推理失败时自动降级为原排序，不影响主检索流程。

显存协作（2026-10-23，6G 显存机器实证）：
本进程的 Stage 0 检索/聊天检索会先加载 reranker 到 GPU，随后 Ollama
llama-server 再加载 7B（权重约 4.7G + KV cache 随上下文增长）——两者
共存瞬间可达 6.8G，超出 6.1G 即原生崩溃：
  - reranker 侧：predict SIGSEGV（except Exception 捕不住，带走整个服务进程）；
  - llama-server 侧：exit status 0xc0000409（栈缓冲区溢出，本次实证）。
对策：推理后立刻把模型挪回 CPU 并清 CUDA 缓存（_release_gpu）；
sentence_transformers 的 predict 每次会自搬回目标设备，无需用前搬运——
检索精排速度不受影响（GPU 上预测），但显存在两次推理之间是让出来的。
另留 RERANKER_DEVICE=cpu 环境变量，可强制全程 CPU（慢约 13s/次）。
"""

import os
from threading import Lock

from config.settings import settings
from utils.log_config import get_logger

_logger = get_logger("reranker")


class LocalReranker:

    def __init__(self):
        self._model = None
        self._lock = Lock()
        self._load_failed = False
        self._device = None  # 加载时所在设备（让出后据此搬回）

    @property
    def available(self) -> bool:
        """模型文件是否就绪（本地加载前提）"""
        if not settings.RERANKER_ENABLED:
            return False
        model_dir = settings.RERANKER_MODEL_PATH
        return (
            os.path.isdir(model_dir)
            and os.path.exists(os.path.join(model_dir, "pytorch_model.bin"))
        )

    def _load(self):
        """懒加载模型（单例 + 线程安全，失败后不再重试）"""
        if self._model is not None or self._load_failed:
            return self._model
        with self._lock:
            if self._model is not None or self._load_failed:
                return self._model
            try:
                os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
                os.environ.setdefault("HF_DATASETS_OFFLINE", "1")
                from sentence_transformers import CrossEncoder
                # device 可配置（RERANKER_DEVICE=cpu 可全程绕开 GPU 争抢）；
                # 空=自动选择，保持既有行为
                device = settings.RERANKER_DEVICE or None
                self._model = CrossEncoder(settings.RERANKER_MODEL_PATH,
                                           max_length=512, device=device)
                self._device = str(next(self._model.model.parameters()).device)
                _logger.info(
                    f"bge-reranker 模型加载成功（交叉编码精排已启用，device={self._device}）")
            except Exception as e:
                self._load_failed = True
                _logger.warning(f"bge-reranker 加载失败，重排序降级为原排序: {e}")
        return self._model

    def _release_gpu(self):
        """推理后把模型挪回 CPU 并清缓存，给 llama-server 等让显存。

        6G 显存：reranker 常驻 + 7B 模型加载 ≈ 6.8G → 必崩（见模块 docstring）。
        注意 sentence_transformers 的 predict 每次会自搬回 self.device，
        所以这里只需"用后释放"，无需"用前搬运"。
        """
        if not self._device or self._device == "cpu":
            return
        try:
            import torch
            if torch.cuda.is_available():
                self._model.to("cpu")
                torch.cuda.empty_cache()
        except Exception:
            pass  # 让显存是优化不是义务，失败静默

    def rerank(self, query: str, results: list, top_k: int = 5, usage=None) -> list:
        # Opt-in only. Existing ranking and authorization remain the default.
        if not getattr(settings, "EVIDENCE_SELECTION_ENABLED", False) or usage != "public_citation":
            return self._model_rerank(query, results, top_k)
        from services.evidence_selection import rank_candidates
        pool = self._model_rerank(query, results, max(top_k, len(results)))
        return rank_candidates(query, pool, usage=usage)[:top_k]

    def _model_rerank(self, query: str, results: list, top_k: int = 5) -> list:
        """对候选结果做交叉编码精排，返回重排后 top_k 条。

        - 模型不可用 / 推理异常时原样返回（由调用方负责截断）
        - 每项补充 rerank_score 字段，便于上层观测
        """
        if not results or not self.available:
            return results
        model = self._load()
        if model is None:
            return results
        try:
            # 中文别名索引（docs/347）：精排读“查询词命中的中文索引文本”，
            # 引用仍返回原始正文。没有 rerank_text 时保持旧行为。
            pairs = [(query, str(r.get("rerank_text") or r.get("content", ""))[:500] or "")
                     for r in results]
            scores = model.predict(pairs)
            for r, s in zip(results, scores):
                r["rerank_score"] = float(s)
            ranked = sorted(results, key=lambda x: x.get("rerank_score", 0), reverse=True)
            _logger.debug(f"reranker 精排 {len(results)} 条候选 → 输出 top_k={top_k}")
            return ranked[:top_k]
        except Exception as e:
            _logger.warning(f"重排序推理失败，降级为原排序: {e}")
            return results
        finally:
            self._release_gpu()


reranker = LocalReranker()
