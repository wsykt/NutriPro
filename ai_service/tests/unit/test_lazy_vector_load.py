# -*- coding: utf-8 -*-
"""向量链惰性化回归测试（2026-10-16）。

确认导入 ai_service 主链路不会在 import 期拉起 BGE 模型权重或 Chroma 客户端
+ BM25 索引；两者都应在**首次检索**时才触发（惰性），避免任何不碰向量检索的
请求（纯 QA / 任务卡 / 记忆 等）被拖慢启动。
"""


def test_embedder_not_loaded_at_import():
    from vector.embedder import embedder
    # 导入后模型尚未加载（首此 encode 才惰性加载）
    assert embedder._model is None


def test_retriever_not_instantiated_at_import():
    from vector.retriever import retriever
    # 代理尚未实例化真实 ChromaRetriever（首次 .search/.add/.count 才实例化）
    assert getattr(retriever, "_instance", None) is None


def test_chat_import_does_not_eager_load():
    """导入聊天主链路（会顺带 import vector.retriever / embedder）也不应触发重活。"""
    import routers.chat  # noqa: F401
    from vector.embedder import embedder
    from vector.retriever import retriever
    assert embedder._model is None
    assert getattr(retriever, "_instance", None) is None
