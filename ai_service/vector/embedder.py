# -*- coding: utf-8 -*-
"""BGE 中文嵌入（知识库检索用）。

模型路径的解析顺序（**这是修复出来的**）
----------------------------------------
原实现直接 ``SentenceTransformer(settings.EMBEDDING_MODEL_NAME, local_files_only=True)``，
而配置值是 ``./models/bge-base-zh-v1.5`` —— 该目录在本机**并不存在**，
于是启动即 ``FileNotFoundError: Path ./models/bge-base-zh-v1.5 not found``，
**整个向量检索链路在这一行就断了**，而模型其实好端端地躺在 HuggingFace 缓存里。

现在按三步解析，每一步都对得起"为什么是这个值"：

1. 配置路径确实是个目录 → 用它（离线加载，适合把模型随包分发）；
2. 否则把配置值当作 **HF 仓库 id**（如 ``BAAI/bge-base-zh-v1.5``）→ 走本地 HF 缓存；
3. 再否则用 ``EMBEDDING_MODEL_REPO`` 兜底（默认 ``BAAI/bge-base-zh-v1.5``）。

三步都失败时抛出**带具体路径与检查建议**的错误 —— 而不是让调用方看到一个
语焉不详的 FileNotFoundError 然后去猜。
"""

import logging
import os

from config.settings import settings

os.environ.setdefault('TRANSFORMERS_OFFLINE', '1')
os.environ.setdefault('HF_DATASETS_OFFLINE', '1')

from sentence_transformers import SentenceTransformer  # noqa: E402

logger = logging.getLogger(__name__)

# BGE 官方推荐的中文检索前缀（非对称检索：查询侧加前缀，文档侧不加）
QUERY_PREFIX = "为这个句子生成向量以用于检索: "


def _looks_like_path(value: str) -> bool:
    """判断配置值是文件系统路径还是 HF 仓库 id。

    两者都可能含 ``/``（``./models/x`` vs ``BAAI/bge-base``），
    所以只靠 ``"/" in value`` 判断会把不存在的本地路径误当成仓库 id ——
    这正是修这个 bug 时踩到的第一个坑。
    """
    value = (value or "").strip()
    if not value:
        return False
    if value.startswith((".", "/", "~", "\\")):
        return True
    # Windows 盘符，如 C:\models\...
    return len(value) > 1 and value[1] == ":"


def resolve_model_source(configured: str = "",
                         repo_fallback: str = "BAAI/bge-base-zh-v1.5"):
    """返回 ``(可加载的模型标识, 说明)``。

    1. 配置路径确实是目录 → 用它（离线加载，适合把模型随包分发）；
    2. 配置值**不像路径**且含 ``/`` → 当作 HF 仓库 id（走本地缓存）；
    3. 其余（路径不存在 / 空）→ 用兜底仓库 id。
    """
    configured = (configured or "").strip()
    if configured and os.path.isdir(configured):
        return configured, f"本地目录 {configured}"
    if configured and not _looks_like_path(configured) and "/" in configured:
        return configured, f"HF 仓库 id（来自配置）{configured}"
    if configured:
        return repo_fallback, (f"配置的本地目录 {configured!r} 不存在，"
                               f"回退到 HF 仓库 id {repo_fallback}")
    return repo_fallback, f"未配置，使用 HF 仓库 id {repo_fallback}"


class BGEEmbedder:

    def __init__(self, model_source: str = ""):
        source, why = resolve_model_source(
            model_source or settings.EMBEDDING_MODEL_NAME,
            getattr(settings, "EMBEDDING_MODEL_REPO", "BAAI/bge-base-zh-v1.5"))
        self.model_source = source
        self.reason = why
        # 惰性加载：模型不在 import / 实例化时拉起，而是在首次 encode 时才加载。
        # 这把 torch + BGE 模型（数百 MB、数秒）从「进程启动期」挪到「首次检索时」，
        # 避免任何不碰向量检索的请求（纯 QA / 任务卡 / 记忆 等）也被拖慢启动。
        self._model = None

    @property
    def model(self):
        if self._model is None:
            self._load()
        return self._model

    def _load(self):
        try:
            self._model = SentenceTransformer(
                self.model_source,
                local_files_only=True,
                trust_remote_code=False,
            )
        except Exception as e:
            raise RuntimeError(
                f"无法加载嵌入模型：{self.reason} → {self.model_source!r}（{type(e).__name__}: {e}）。\n"
                f"排查建议：① 确认模型已下载到本地（HF 缓存或 "
                f"EMBEDDING_MODEL_NAME 指向的目录）；"
                f"② 或把 EMBEDDING_MODEL_NAME 设为存在的本地目录；"
                f"③ 首次下载需临时取消离线模式。"
            ) from e
        logger.info("嵌入模型已加载（惰性）：%s（%s）", self.model_source, self.reason)

    def encode(self, texts):
        """编码**文档**。不加查询前缀。

        BGE 的用法是不对称的：查询加前缀、文档不加。两边都加会让文档向量
        偏离训练时的分布，检索效果打折。

        之前这里对文档也加了前缀 —— `flywheel/similarity.py` 用 `encode()`
        编码候选文本，等于每篇文档都被当成查询处理。已修正。

        注意：调用方如果拿 `encode()` 当查询用，应该改用 `encode_query()`。
        """
        model = self.model  # 首次调用触发惰性加载
        if isinstance(texts, str):
            texts = [texts]
        emb = model.encode(texts, normalize_embeddings=True)
        return emb

    def encode_query(self, text):
        """编码**查询**。加 BGE 的检索前缀。"""
        model = self.model
        emb = model.encode([f"{QUERY_PREFIX}{text}"], normalize_embeddings=True)
        return emb[0]


embedder = BGEEmbedder()
