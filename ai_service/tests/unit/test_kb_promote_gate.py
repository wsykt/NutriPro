"""暂存 → 正式的提升闸门（S1.3）。

背景
----
`kb_forge.ingest.promote()` 原来**只检查 collection 白名单，完全不看审核状态**。
而写入 staging 时 `status` 恒为 `draft`（见 `_meta`），所以「评测通过再提升」
实际只是人工约定，没有任何技术约束 —— 任何 draft 条目只要知道 id，
`--promote` 一敲就进了线上检索集合。

对比之下 `kb_forge.shadow_retrieval.ShadowRetriever` 在**检索侧**有严格的
review_status 校验。写入侧敞开、读取侧收紧，等于门只装了半扇。

这里钉住修复后的口径：
- 默认（reviewed=False）只放行 `review_status`/`status` 为 `approved` 的条目；
- `reviewed=True`（对应 CLI 的 `--i-have-reviewed`）才跳过状态检查；
- 目标集合仍受 `KNOWLEDGE_TARGETS` 白名单约束。
"""
from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path

import pytest

from kb_forge.ingest import promote

SERVICE_ROOT = Path(__file__).resolve().parents[2]


class FakeCollection:
    """够用的假集合：只实现 promote 用到的 get / upsert。"""

    def __init__(self, items=None):
        self.items = items or {}
        self.upserted = []

    def get(self, ids=None, include=None):
        got = [i for i in (ids or []) if i in self.items]
        return {
            "ids": got,
            "documents": [self.items[i][0] for i in got],
            "metadatas": [self.items[i][1] for i in got],
        }

    def upsert(self, ids, documents, metadatas):
        self.upserted.append(list(zip(ids, documents, metadatas)))


@pytest.fixture
def fake_env(monkeypatch):
    """把 vector.retriever 换成一个不加载模型的假对象。

    注意要预先把 `kb_guide` 放进 `collections`，否则 `ensure_collection`
    会去 new 一个 BGEEmbeddingFunction —— 测试环境不该为此拉模型。
    """
    policy_fields = {"public_citation_eligible": False, "provenance_type": "unknown"}
    staging = FakeCollection({
        # 典型情况：新写入的暂存条目，status 是 draft
        "draft-1": ("草稿内容", dict(
            {"collection": "kb_guide", "status": "draft"}, **policy_fields)),
        # 已审核的条目
        "approved-1": ("已审内容", dict(
            {"collection": "kb_guide", "review_status": "approved"}, **policy_fields)),
        # 集合不在白名单
        "evil-col": ("内容", dict(
            {"collection": "kb_evil", "review_status": "approved"}, **policy_fields)),
        # 存量暂存条目：审核通过但缺写入必填策略字段
        "legacy-approved": ("历史内容", {
            "collection": "kb_guide", "review_status": "approved"}),
    })
    target = FakeCollection()
    fake_retriever = types.SimpleNamespace(
        client=types.SimpleNamespace(get_collection=lambda _name: staging),
        collections={"kb_guide": target},
        _build_bm25_index=lambda: None,
    )
    module = types.ModuleType("vector.retriever")
    module.retriever = fake_retriever
    module.BGEEmbeddingFunction = object
    monkeypatch.setitem(sys.modules, "vector.retriever", module)
    return staging, target


class TestPromoteGate:
    def test_draft_is_blocked_by_default(self, fake_env):
        _, target = fake_env
        out = promote(["draft-1"])

        assert out["promoted"] == 0
        assert len(out["blocked"]) == 1
        cid, why = out["blocked"][0]
        assert cid == "draft-1"
        assert "approved" in why
        # 关键：没有写进正式集合
        assert target.upserted == []

    def test_approved_passes_without_override(self, fake_env):
        _, target = fake_env
        out = promote(["approved-1"])

        assert out["promoted"] == 1
        assert out["blocked"] == []
        assert len(target.upserted) == 1
        assert target.upserted[0][0][0] == "approved-1"

    def test_reviewed_flag_skips_status_check(self, fake_env):
        """--i-have-reviewed 的语义：操作者显式声明已人工审定。"""
        _, target = fake_env
        out = promote(["draft-1"], reviewed=True)

        assert out["promoted"] == 1
        assert out["blocked"] == []
        assert len(target.upserted) == 1

    def test_missing_policy_fields_blocked_even_if_reviewed(self, fake_env):
        """存量暂存条目缺 public_citation_eligible/provenance_type 时禁止提升。

        读取侧对这些历史条目仍有兼容口径，但写入侧不能沿用
        “缺字段就当默认放行”的旧行为。
        """
        _, target = fake_env
        out = promote(["legacy-approved"], reviewed=True)

        assert out["promoted"] == 0
        assert len(out["blocked"]) == 1
        cid, why = out["blocked"][0]
        assert cid == "legacy-approved"
        assert "public_citation_eligible" in why
        assert "provenance_type" in why
        assert target.upserted == []

    def test_unknown_collection_still_rejected(self, fake_env):
        """白名单是独立约束，不因 reviewed=True 而放开。"""
        out = promote(["evil-col"], reviewed=True)
        assert out["promoted"] == 0
        assert "evil-col" in out["missing"]

    def test_mixed_batch_only_promotes_approved(self, fake_env):
        _, target = fake_env
        out = promote(["draft-1", "approved-1"])

        assert out["promoted"] == 1
        assert len(out["blocked"]) == 1
        promoted_ids = [row[0] for row in target.upserted[0]]
        assert promoted_ids == ["approved-1"]

    def test_promoted_metadata_strips_staging_markers(self, fake_env):
        _, target = fake_env
        promote(["approved-1"])
        meta = target.upserted[0][0][2]
        assert "status" not in meta
        assert "staged_at" not in meta
        assert "promoted_at" in meta


class TestCliGate:
    """CLI 层也必须拦住，否则函数层再严也白搭。"""

    def _run(self, *args):
        return subprocess.run(
            [sys.executable, "scripts/kb_forge.py", *args],
            cwd=str(SERVICE_ROOT),
            capture_output=True, text=True, timeout=120,
        )

    def test_promote_without_confirmation_exits_2(self):
        r = self._run("--promote", "some-id")
        assert r.returncode == 2
        assert "拒绝执行" in r.stdout
        assert "--i-have-reviewed" in r.stdout

    def test_direct_without_confirmation_exits_2(self):
        r = self._run("--direct")
        assert r.returncode == 2
        assert "拒绝执行" in r.stdout
