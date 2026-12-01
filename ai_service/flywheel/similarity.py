# -*- coding: utf-8 -*-
"""相似度后端：优先用 BGE 向量，不可用时**确定性降级**。

为什么需要这一层
----------------
线上用的是 ``vector/embedder.py`` 的 BGE，但它依赖 ``sentence_transformers``
（重依赖，还要下载模型）。这带来两个问题：

1. **离线/CI/单测跑不了** —— 于是"飞轮能不能用"永远只能在装了模型的机器上验证，
   等于没有回归保护；
2. **降级会静默发生** —— 一旦 BGE 加载失败，如果代码悄悄退回一个弱相似度，
   召回质量下降没人知道。

所以这里把后端做成显式的：

- ``BgeBackend``：真实向量，语义相似度；
- ``NgramBackend``：字符 n-gram 余弦，**确定性、零依赖**，用于测试与降级；
- 每次召回都把**实际使用的后端名**写进 trace —— 这样"某天召回变差"能立刻
  看出来是后端降级导致的，而不是去猜模型问题。

两个后端的分数**不可互相比较**（量纲不同），所以阈值也要分后端配置：
``min_sim.bge`` 与 ``min_sim.ngram``。
"""

import hashlib
import logging
import math
import threading
from collections import Counter
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

BACKEND_BGE = "bge"
BACKEND_NGRAM = "ngram"

# 阈值**按实测分布定**，不是拍脑袋 —— 而且两个后端的量纲差别很大。
#
# 字符 n-gram 在中文短问句上的实测分布（见 tests/unit/test_flywheel.py 的用例）：
#   同义：0.333（孕期可以喝酒吗 ↔ 孕期能不能喝酒）
#         0.433 / 0.738
#   异义：0.000 ~ 0.136
# 同义的最低值只有 0.33 —— 曾经把 ngram 阈值定成 0.80（照搬 BGE 的直觉），
# 结果是**这个后端几乎召回不到任何东西**：每次都能跑、永远没有命中，
# 而且不会报错。这正是"阈值必须实测"的典型例子。
#
# 取 0.25：高于异义上沿(0.14)、低于同义下沿(0.33)，两侧都留了余量。
DEFAULT_MIN_SIM = {
    BACKEND_BGE: 0.72,
    BACKEND_NGRAM: 0.25,
}


def _ngrams(text: str, n: int = 2) -> Counter:
    text = (text or "").strip()
    if len(text) < n:
        return Counter({text: 1} if text else {})
    return Counter(text[i:i + n] for i in range(len(text) - n + 1))


def ngram_similarity(a: str, b: str, n: int = 2) -> float:
    """字符 n-gram 余弦相似度（0~1）。确定性、零依赖。"""
    va, vb = _ngrams(a, n), _ngrams(b, n)
    if not va or not vb:
        return 0.0
    common = set(va) & set(vb)
    dot = sum(va[k] * vb[k] for k in common)
    na = math.sqrt(sum(v * v for v in va.values()))
    nb = math.sqrt(sum(v * v for v in vb.values()))
    if not na or not nb:
        return 0.0
    # 钳到 [0,1]：浮点误差会让"完全相同"的文本算出 1.0000000000000002，
    # 而阈值比较是 `<` —— 大于 1 的分数会让"恰好相同"绕不过本该拦住它的阈值。
    return max(0.0, min(1.0, dot / (na * nb)))


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if not na or not nb:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


class SimilarityBackend:
    """相似度后端接口。"""

    name = "base"

    def similarity(self, query: str, texts: Sequence[str]) -> List[float]:
        raise NotImplementedError

    @property
    def available(self) -> bool:
        return True


class NgramBackend(SimilarityBackend):
    """字符 n-gram 余弦。确定性、零依赖 —— 单测与降级都用它。"""

    name = BACKEND_NGRAM

    def __init__(self, n: int = 2):
        self.n = n

    def similarity(self, query: str, texts: Sequence[str]) -> List[float]:
        return [ngram_similarity(query, t, self.n) for t in texts]


class BgeBackend(SimilarityBackend):
    """BGE 向量相似度。惰性加载 —— 导入本模块不应连带拉起重依赖。

    语料向量缓存（单槽，按语料内容哈希失效）
    ----------------------------------------
    召回发生在**每一次请求**的注入路径上（A 层与 C 回退都调用），而
    ``similarity()`` 每次都会把全库问题重新编码 —— 237 条约 12 秒/次，
    库越大越慢。没有缓存时"飞轮转起来了"的代价是每个请求慢十几秒。

    这次修得晚，是因为它恰好被另一个缺陷遮住：样本 func_type 全空时
    ``recall()`` 的 pool 为空、**提前返回**，根本没走到 similarity ——
    "库里有样本一条都用不上"和"用得上了但慢 12 秒"是两个 bug，
    前者把后者藏了起来（2026-10-14 回填样本打标后才暴露）。
    """

    name = BACKEND_BGE

    def __init__(self):
        self._embedder = None
        self._failed = False
        self._cache_key: Optional[str] = None
        self._cache_vecs = None
        self._lock = threading.Lock()

    def _ensure(self) -> bool:
        if self._embedder is not None:
            return True
        if self._failed:
            return False
        try:
            from vector.embedder import embedder  # 惰性：导入失败可降级
            self._embedder = embedder
            return True
        except Exception as e:  # pragma: no cover - 依赖缺失环境
            logger.warning("BGE 向量后端不可用，将降级：%s", e)
            self._failed = True
            return False

    @property
    def available(self) -> bool:
        return self._ensure()

    def similarity(self, query: str, texts: Sequence[str]) -> List[float]:
        if not texts:
            return []
        if not self._ensure():  # pragma: no cover
            return [0.0] * len(texts)
        q = self._embedder.encode_query(query)
        # 语料指纹：内容不变则命中缓存。join 用 \\x01 分隔，避免
        # ["ab","c"] 与 ["a","bc"] 拼出同一个串。
        key = hashlib.sha1("\x01".join(texts).encode("utf-8")).hexdigest()
        with self._lock:
            if key != self._cache_key:
                self._cache_vecs = self._embedder.encode(list(texts))
                self._cache_key = key
            vecs = self._cache_vecs
        return [cosine(q, v) for v in vecs]


class EmbeddingBackend:
    """按可用性挑选后端，并把**实际选中的后端名**暴露出来。

    选中的后端名必须一路带到 trace —— 否则"某天召回质量下降"时，
    无法判断是模型变差了还是相似度后端静默降级了。
    """

    def __init__(self, prefer: str = BACKEND_BGE,
                 *, force: Optional[str] = None):
        self._backends: Dict[str, SimilarityBackend] = {
            BACKEND_BGE: BgeBackend(),
            BACKEND_NGRAM: NgramBackend(),
        }
        self._chosen: Optional[SimilarityBackend] = None
        self._prefer = prefer
        if force:
            self._chosen = self._backends.get(force)
            if self._chosen is None:
                raise ValueError(f"未知相似度后端：{force!r}")

    @property
    def backend(self) -> SimilarityBackend:
        if self._chosen is None:
            preferred = self._backends.get(self._prefer)
            if preferred is not None and preferred.available:
                self._chosen = preferred
            else:
                self._chosen = self._backends[BACKEND_NGRAM]
        return self._chosen

    @property
    def name(self) -> str:
        return self.backend.name

    @property
    def degraded(self) -> bool:
        """是否发生了降级（当前后端不是首选）。"""
        return self.backend.name != self._prefer

    def min_sim(self, overrides: Optional[Dict[str, float]] = None) -> float:
        table = dict(DEFAULT_MIN_SIM)
        if overrides:
            table.update({k: v for k, v in overrides.items() if v})
        return table.get(self.name, DEFAULT_MIN_SIM[BACKEND_NGRAM])

    def similarity(self, query: str, texts: Sequence[str]) -> List[float]:
        return self.backend.similarity(query, texts)


_default_backend: Optional[EmbeddingBackend] = None


def get_backend(force: Optional[str] = None) -> EmbeddingBackend:
    """取全局后端；``force`` 用于测试固定后端（如 ``"ngram"``）。"""
    global _default_backend
    if force:
        return EmbeddingBackend(force=force)
    if _default_backend is None:
        try:
            from config.settings import settings
            prefer = getattr(settings, "FLYWHEEL_SIM_BACKEND", BACKEND_BGE)
        except Exception:
            prefer = BACKEND_BGE
        _default_backend = EmbeddingBackend(prefer=prefer)
    return _default_backend
