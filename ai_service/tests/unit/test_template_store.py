"""模板库（SQLite 权威副本）与双向对账测试。

背景（本文件存在的原因）
------------------------
线上真实状态曾是 **SQLite 1433 条完整模板、Chroma kb_templates 0 条** ——
模板召回走 Chroma，于是永远召回不到任何模板：A 方案的
「模板召回 + 改写」机制从上线那天起就没生效过，静默退化成纯 LLM 生成。

根因是 ``reconcile`` **方向做反了**：只做「Chroma → SQLite」单向回补，
而真实断链正好是反方向（SQLite 有、Chroma 无），于是每次对账都
安静地打印 ``only_sqlite_count: 1433`` 然后什么都不做。

这些测试钉住双向行为，防止再退化回单向。
"""

import json
from typing import List

import pytest

from services.template_store import TemplateStore


class _FakeCollection:
    """模拟 Chroma 集合的 get/upsert/count（不引入真 BGE/chromadb）。"""

    def __init__(self, docs=None):
        # id -> (document, metadata)
        self.docs = dict(docs or {})

    def get(self, include=None):
        ids = list(self.docs)
        return {
            "ids": ids,
            "documents": [self.docs[i][0] for i in ids],
            "metadatas": [self.docs[i][1] for i in ids],
        }

    def upsert(self, ids=None, documents=None, metadatas=None):
        for i, d, m in zip(ids, documents, metadatas):
            self.docs[i] = (d, m)

    def count(self):
        return len(self.docs)


class _FakeRetriever:
    def __init__(self, templates_docs=None):
        self.collections = {"kb_templates": _FakeCollection(templates_docs)}


@pytest.fixture
def store(tmp_path):
    return TemplateStore(db_path=str(tmp_path / "templates.db"))


def _seed_sqlite(store, n=3, prefix="tpl_a"):
    for i in range(n):
        store.upsert(
            f"{prefix}_{i}",
            f"模板正文 {prefix}_{i}",
            {"func_type": "qa", "target_crowd": "健身人群",
             "bmi_id": "very_low", "template_type": "ai_template"},
            full_content=f"完整版 {prefix}_{i}",
        )


# ----------------------------------------------------------------------
# 基础读写
# ----------------------------------------------------------------------

def test_upsert_and_count(store):
    _seed_sqlite(store, 3)
    assert store.count() == 3
    assert store.all_ids() == {"tpl_a_0", "tpl_a_1", "tpl_a_2"}


def test_upsert_is_idempotent(store):
    _seed_sqlite(store, 2)
    _seed_sqlite(store, 2)
    assert store.count() == 2, "同 id 重复 upsert 不得产生新行"


# ----------------------------------------------------------------------
# 双向对账（核心回归）
# ----------------------------------------------------------------------

def test_reconcile_backfills_chroma_when_sqlite_has_templates(store):
    """**核心回归**：SQLite 有、Chroma 无 → 必须灌进 Chroma。

    这就是线上真实发生过的断链：1433 条模板躺在 SQLite，
    检索主库 Chroma 是空的，模板召回永远走空。
    """
    _seed_sqlite(store, 3)
    retriever = _FakeRetriever()  # Chroma 侧空

    result = store.reconcile(retriever)

    assert result["checked"] is True
    assert result["backfilled_to_chroma"] == 3, (
        "SQLite 独有的模板没有灌进 Chroma —— 模板召回会继续走空")
    assert result["only_sqlite_count"] == 3
    assert retriever.collections["kb_templates"].count() == 3


def test_reconcile_backfills_sqlite_when_chroma_has_templates(store):
    """反向：Chroma 有、SQLite 无 → 补进 SQLite（保留原行为）。"""
    retriever = _FakeRetriever({
        "tpl_b_0": ("正文0", {"template_type": "ai_template",
                              "func_type": "qa", "target_crowd": "孕妇"}),
    })

    result = store.reconcile(retriever)

    assert result["backfilled_to_sqlite"] == 1
    assert "tpl_b_0" in store.all_ids()


def test_reconcile_noop_when_both_sides_match(store):
    """两侧一致时不得重复写入（幂等，启动反复调用安全）。"""
    _seed_sqlite(store, 2)
    retriever = _FakeRetriever({
        "tpl_a_0": ("模板正文 tpl_a_0", {"template_type": "ai_template"}),
        "tpl_a_1": ("模板正文 tpl_a_1", {"template_type": "ai_template"}),
    })

    result = store.reconcile(retriever)

    assert result["backfilled_to_chroma"] == 0
    assert result["backfilled_to_sqlite"] == 0
    assert result["only_sqlite_count"] == 0


def test_reconcile_warns_when_sqlite_majority_missing_in_chroma(store, monkeypatch):
    """SQLite 独有占比高时必须 warning —— 那是模板链路断裂的信号。

    原实现只打 info，于是"1433 条只在 SQLite"这种明显异常
    看起来跟正常状态一模一样。

    用 spy 而不是 caplog：项目的 log_config 给 logger 挂了自有 handler，
    caplog 依赖 root 传播，会被其他测试对日志系统的重置污染
    （单独跑过、全量挂 —— 正是那种"测试之间互相影响"的坑）。
    """
    import services.template_store as ts_mod

    warnings: List[str] = []

    class _SpyLogger:
        def warning(self, msg, *args):
            warnings.append(msg % args if args else str(msg))

        def info(self, *args, **kwargs):
            pass

    monkeypatch.setattr(ts_mod, "logger", _SpyLogger())

    _seed_sqlite(store, 10)
    retriever = _FakeRetriever()

    store.reconcile(retriever)

    assert any("断裂" in w or "缺失" in w for w in warnings), (
        f"模板大面积缺失时应告警，实际日志：{warnings}")


def test_reconcile_strips_non_scalar_metadata(store):
    """灌 Chroma 的 metadata 必须是标量 —— None/空串一律剔除。

    Chroma metadata 不接受 None；带上去会在 upsert 时报错，
    而报错发生在回填循环里，可能把整批回填打断。
    """
    store.upsert("tpl_c_0", "正文", {
        "func_type": "qa", "target_crowd": "孕妇",
        "template_type": "ai_template", "note": None, "extra": "",
    })
    retriever = _FakeRetriever()

    store.reconcile(retriever)

    meta = retriever.collections["kb_templates"].docs["tpl_c_0"][1]
    assert "note" not in meta and "extra" not in meta, (
        f"None/空串没有被剔除：{meta}")
    # 检索依赖的字段必须齐
    for key in ("template_type", "func_type", "target_crowd"):
        assert meta.get(key), f"关键字段 {key} 缺失，检索侧会过滤掉这条"


def test_reconcile_sets_required_metadata_defaults(store):
    """metadata_json 为空的行，关键字段也要补默认值（否则检索过滤不到）。"""
    store.upsert("tpl_d_0", "正文", {})  # 空 metadata
    retriever = _FakeRetriever()

    store.reconcile(retriever)

    meta = retriever.collections["kb_templates"].docs["tpl_d_0"][1]
    assert meta.get("template_type") == "ai_template"
    assert meta.get("func_type") == ""
    assert "target_crowd" in meta, "人群键必须存在（检索侧按它做 where 过滤）"


def test_reconcile_skips_empty_content(store):
    """content 为空的行不灌 Chroma（空 document 没有检索价值）。"""
    store.upsert("tpl_e_0", "", {"template_type": "ai_template"})
    retriever = _FakeRetriever()

    result = store.reconcile(retriever)

    assert retriever.collections["kb_templates"].count() == 0
    assert result["backfilled_to_chroma"] == 0


# ----------------------------------------------------------------------
# 模板召回阈值（按实测分布定，防"顺手调回 0.40"）
# ----------------------------------------------------------------------

def test_template_min_similarity_sits_between_measured_bands():
    """阈值必须落在实测的「不相关上沿」与「相关下沿」之间。

    实测分布（cosine space 修复后，kb_templates 1422 条）：
      相关查询（同义/近义变体）：0.626 ~ 0.740
      不相关查询（天气/数学/泛任务）：0.435 ~ 0.520
    本测试把这两个边界钉死 —— 该阈值改过三次、每次都是没实测：
      ① 0.40（L2/cosine 语义错配下同义变体大量漏召）
      ② 0.25（按 1-L2 错误值定，cosine 修复后会把不相关查询也召回）
      ③ 0.55（按 cosine 实测分布定，即当前值）
    """
    from config.settings import settings

    related_low = 0.6262      # "高血压适合什么运动"
    unrelated_high = 0.5195   # "帮我写一篇科普文章"
    thr = settings.TEMPLATE_MIN_SIMILARITY
    assert unrelated_high < thr <= related_low, (
        f"阈值 {thr} 未落在不相关上沿 {unrelated_high} 与相关下沿 {related_low} 之间")


# ----------------------------------------------------------------------
# 模板召回阈值（按实测分布定，防"顺手调回 0.40"）
# ----------------------------------------------------------------------

def test_template_min_similarity_sits_between_measured_bands():
    """阈值必须落在实测的「不相关上沿」与「相关下沿」之间。

    实测分布（cosine space 修复后，kb_templates 1422 条）：
      相关查询（同义/近义变体）：0.626 ~ 0.740
      不相关查询（天气/数学/泛任务）：0.435 ~ 0.520
    本测试把这两个边界钉死 —— 该阈值改过三次、每次都是没实测：
      ① 0.40（L2/cosine 语义错配下同义变体大量漏召）
      ② 0.25（按 1-L2 错误值定，cosine 修复后会把不相关查询也召回）
      ③ 0.55（按 cosine 实测分布定，即当前值）
    """
    from config.settings import settings

    related_low = 0.6262      # "高血压适合什么运动"
    unrelated_high = 0.5195   # "帮我写一篇科普文章"
    thr = settings.TEMPLATE_MIN_SIMILARITY
    assert unrelated_high < thr <= related_low, (
        f"阈值 {thr} 未落在不相关上沿 {unrelated_high} 与相关下沿 {related_low} 之间")
