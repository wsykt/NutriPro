# -*- coding: utf-8 -*-
import sys
import types


def _stub_sentence_transformers():
    """检索模块顶层只导入类；单元测试不加载 1GB 模型。"""
    if "sentence_transformers" in sys.modules:
        return
    mod = types.ModuleType("sentence_transformers")

    class SentenceTransformer:  # pragma: no cover - 仅占位
        def __init__(self, *a, **k):
            raise RuntimeError("unit-test stub")

    class CrossEncoder:  # pragma: no cover - 仅占位
        def __init__(self, *a, **k):
            raise RuntimeError("unit-test stub")

    mod.SentenceTransformer = SentenceTransformer
    mod.CrossEncoder = CrossEncoder
    sys.modules["sentence_transformers"] = mod


_stub_sentence_transformers()

from vector.reranker import LocalReranker  # noqa: E402
from vector.retriever import ChromaRetriever  # noqa: E402
from config.settings import settings  # noqa: E402
import vector.reranker as reranker_module  # noqa: E402


class FakeModel:
    def __init__(self):
        self.pairs = None

    def predict(self, pairs):
        self.pairs = list(pairs)
        return [0.1 * i for i in range(len(pairs))]


def test_rerank_uses_alias_text_but_keeps_content(tmp_path, monkeypatch):
    model_dir = tmp_path / "bge-reranker"
    model_dir.mkdir()
    (model_dir / "pytorch_model.bin").write_bytes(b"stub")
    monkeypatch.setattr(settings, "RERANKER_ENABLED", True)
    monkeypatch.setattr(settings, "RERANKER_MODEL_PATH", str(model_dir))

    r = LocalReranker()
    r._model = FakeModel()
    results = [
        {"content": "ORIGINAL-1", "rerank_text": "中文别名索引一"},
        {"content": "ORIGINAL-2", "rerank_text": "中文别名索引二"},
    ]
    out = r._model_rerank("问题", results, top_k=2)
    assert r._model.pairs[0][1] == "中文别名索引一"
    assert {x["content"] for x in out} == {"ORIGINAL-1", "ORIGINAL-2"}


def test_rerank_falls_back_to_content_when_no_alias(tmp_path, monkeypatch):
    model_dir = tmp_path / "bge-reranker"
    model_dir.mkdir()
    (model_dir / "pytorch_model.bin").write_bytes(b"stub")
    monkeypatch.setattr(settings, "RERANKER_ENABLED", True)
    monkeypatch.setattr(settings, "RERANKER_MODEL_PATH", str(model_dir))
    r = LocalReranker()
    r._model = FakeModel()
    r._model_rerank("问题", [{"content": "ORIGINAL"}], top_k=1)
    assert r._model.pairs[0][1] == "ORIGINAL"


def test_family_key_and_cap_keep_order():
    r = object.__new__(ChromaRetriever)
    a = {"metadata": {"source_id": "s1", "locator": {"table": "T1", "column": "能量"}}}
    b = {"metadata": {"source_id": "s1", "locator": "table=T1&column=能量"}}
    c = {"metadata": {"source_id": "s1", "locator": "表1 第3行"}}
    assert r._family_key(a) == "s1|T1|能量"
    assert r._family_key(b) == "s1|T1|能量"
    assert r._family_key(c) is None  # 无表列定位不分组
    a3 = {"metadata": {"source_id": "s1", "locator": {"table": "T1", "column": "能量"}}}
    other = {"metadata": {"source_id": "s2", "locator": {"table": "T1"}}}
    ranked = [a, b, a3, other]
    out, moved = r._apply_family_policy(ranked, {"cap": 2})
    assert moved == 1
    assert out[:3] == [a, b, other]
    assert out[3] is a3


def test_resolve_alias_hits_returns_original_record():
    r = object.__new__(ChromaRetriever)
    target = {
        "ids": ["doc-1"],
        "documents": ["原始正文"],
        "metadatas": [{"source_id": "src", "review_status": "approved"}],
    }

    class FakeCol:
        def get(self, ids, include):
            assert ids == ["doc-1"]
            return target

    r._get_collection = lambda name: FakeCol()
    hits = [{
        "content": "别名索引文本",
        "_id": "alias-1",
        "_collection": "kb_alias_food",
        "similarity": 0.8,
        "metadata": {
            "_alias_target_collection": "kb_food",
            "_alias_target_id": "doc-1",
        },
    }]
    out, unresolved = r._resolve_alias_hits(hits, ["kb_alias_food"], rerank_text="alias")
    assert unresolved == 0
    assert out[0]["content"] == "原始正文"
    assert out[0]["metadata"]["_collection"] == "kb_food"
    assert out[0]["metadata"]["_document_id"] == "doc-1"
    assert out[0]["rerank_text"] == "别名索引文本"

    # 融合层可能只保留 metadata 里的集合/id，顶层键丢失也要能解析
    fused = [{
        "content": "别名索引文本",
        "similarity": 0.8,
        "metadata": {
            "_collection": "kb_alias_food",
            "_document_id": "alias-2",
            "_alias_target_collection": "kb_food",
            "_alias_target_id": "doc-1",
        },
    }]
    out2, unresolved2 = r._resolve_alias_hits(fused, ["kb_alias_food"], rerank_text="alias")
    assert unresolved2 == 0 and out2[0]["content"] == "原始正文"


def test_hybrid_retrieve_alias_and_family_policy(monkeypatch):
    r = object.__new__(ChromaRetriever)
    r._bm25_states = {"kb_food": {}, "kb_alias_food": {}}
    r._rebuild_bm25_if_dirty = lambda: None
    r._ensure_alias_collection = lambda name: None
    r._all_collection_names = lambda: ["kb_food"]
    hit = {
        "content": "别名文本",
        "_id": "alias-1",
        "_collection": "kb_alias_food",
        "similarity": 0.9,
        "metadata": {"_alias_target_collection": "kb_food",
                     "_alias_target_id": "doc-1"},
    }
    r.search = lambda *a, **k: [hit]
    r._get_collection = lambda name: type("C", (), {
        "get": lambda self, ids, include: {
            "documents": ["原文"],
            "metadatas": [{"source_id": "s1", "locator": {"table": "T", "column": "C"},
                           "review_status": "approved"}],
        }
    })()
    monkeypatch.setattr(settings, "RERANKER_CANDIDATE_MULTIPLIER", 3)
    import utils.retrieval_utils as ru
    plain = {"content": "普通命中", "similarity": 0.5,
             "metadata": {"_collection": "kb_guide", "_document_id": "g1"}}
    direct = {"content": "原文（正文直中）", "similarity": 0.95,
              "metadata": {"_collection": "kb_food", "_document_id": "doc-1"}}
    monkeypatch.setattr(ru, "hybrid_search_multi", lambda **k: [dict(hit), dict(plain), dict(direct)])
    monkeypatch.setattr(reranker_module.reranker, "rerank", lambda q, res, top_k, usage: res)
    diag = {}
    out = r.hybrid_retrieve("菠菜", top_k=3, alias_collections=["kb_alias_food"],
                            rerank_text="alias", family_policy={"cap": 2}, diagnostics=diag)
    assert len(out) == 2  # 非别名命中不能被 (None,None) 去重吃掉
    assert {x["content"] for x in out} == {"原文（正文直中）", "普通命中"}
    merged = next(x for x in out if (x.get("metadata") or {}).get("_document_id") == "doc-1")
    assert merged["rerank_text"] == "别名文本"  # 正文直中 + 别名同源，精排仍读别名
    assert diag["alias_resolved"] == 1
    assert diag["family_policy"] == {"cap": 2}
