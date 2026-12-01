# -*- coding: utf-8 -*-
"""服务端证据可见集：只从台账解析，拒绝空集绕过。"""

from __future__ import annotations

import json
import sqlite3

import pytest

from agent.team.access_gate import AccessGate, StaticRelationGateway
from agent.team.evidence_visibility import (
    EvidenceVisibilityError,
    RegistryEvidenceVisibility,
    StaticEvidenceVisibility,
)


def _registry(path):
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE source (
            source_id TEXT PRIMARY KEY,
            locator TEXT,
            label TEXT,
            review_status TEXT NOT NULL
        );
        CREATE TABLE chunk (
            chunk_id TEXT PRIMARY KEY,
            normalized_hash TEXT NOT NULL,
            text TEXT NOT NULL
        );
        CREATE TABLE alias (
            collection_name TEXT,
            document_id TEXT,
            chunk_id TEXT,
            source_id TEXT,
            role TEXT,
            metadata_json TEXT,
            original_document TEXT,
            review_status TEXT NOT NULL,
            PRIMARY KEY (collection_name, document_id)
        );
        """
    )
    rows = [
        # source_id, locator, source_review, metadata
        (
            "src-approved",
            "local-pdf:guide.pdf#p13",
            "approved",
            {
                "collection": "kb_crowd",
                "document_id": "doc-approved",
                "source": "中国居民膳食指南",
                "provenance_type": "official_primary",
                "review_status": "approved",
                "allowed_usages": ["public_citation"],
            },
        ),
        (
            "src-pending",
            "local-pdf:pending.pdf#p1",
            "pending_review",
            {
                "collection": "kb_crowd",
                "document_id": "doc-pending",
                "source": "中国居民膳食指南",
                "review_status": "pending_review",
                "allowed_usages": ["public_citation"],
            },
        ),
        (
            "src-ineligible",
            "local-pdf:no-public.pdf#p2",
            "approved",
            {
                "collection": "kb_crowd",
                "document_id": "doc-ineligible",
                "source": "中国居民膳食指南",
                "provenance_type": "official_primary",
                "review_status": "approved",
                "public_citation_eligible": False,
                "allowed_usages": ["public_citation"],
            },
        ),
        (
            "src-internal",
            "local-pdf:dialogue.pdf#p3",
            "approved",
            {
                "collection": "kb_v5",
                "document_id": "doc-internal",
                "source": "用户对话沉淀",
                "source_channel": "user_dialogue",
                "review_status": "approved",
                "allowed_usages": ["internal_reference"],
            },
        ),
    ]
    for source_id, locator, review, metadata in rows:
        conn.execute(
            "INSERT INTO source VALUES (?,?,?,?)",
            (source_id, locator, source_id, review),
        )
        conn.execute(
            "INSERT INTO chunk VALUES (?,?,?)",
            (f"chunk-{source_id}", "hash", "text"),
        )
        conn.execute(
            "INSERT INTO alias VALUES (?,?,?,?,?,?,?,?)",
            ("kb_crowd", f"doc-{source_id}", f"chunk-{source_id}", source_id,
             "primary", json.dumps(metadata), None, review),
        )
    conn.commit()
    conn.close()


def _gate(confirmed=((1, 2),)):
    return AccessGate(StaticRelationGateway(confirmed=set(confirmed)))


def test_registry_returns_only_approved_and_usage_allowed(tmp_path):
    path = tmp_path / "registry.sqlite3"
    _registry(path)
    resolver = RegistryEvidenceVisibility(str(path))

    public = resolver.visible_refs(
        actor_id=1, subject_id=2, usage="public_citation", gate=_gate())

    assert "local-pdf:guide.pdf#p13" in public
    assert "src-approved" in public
    assert "local-pdf:pending.pdf#p1" not in public       # 来源未批准
    assert "local-pdf:no-public.pdf#p2" not in public     # 明确不可公开
    assert "local-pdf:dialogue.pdf#p3" not in public      # 只能内部参考

    internal = resolver.visible_refs(
        actor_id=1, subject_id=2, usage="internal_reference", gate=_gate())
    assert "local-pdf:dialogue.pdf#p3" in internal
    assert "src-internal" in internal


def test_denied_actor_raises_instead_of_empty_set(tmp_path):
    path = tmp_path / "registry.sqlite3"
    _registry(path)
    resolver = RegistryEvidenceVisibility(str(path))

    with pytest.raises(EvidenceVisibilityError) as exc:
        resolver.visible_refs(actor_id=9, subject_id=2,
                              usage="public_citation", gate=_gate())

    assert exc.value.code == "EVIDENCE_VISIBILITY_DENIED"
    assert exc.value.http_status == 403


def test_missing_registry_fails_closed(tmp_path):
    resolver = RegistryEvidenceVisibility(str(tmp_path / "missing.sqlite3"))

    with pytest.raises(EvidenceVisibilityError) as exc:
        resolver.visible_refs(actor_id=1, subject_id=2,
                              usage="public_citation", gate=_gate())

    assert exc.value.code == "EVIDENCE_VISIBILITY_UNAVAILABLE"
    assert exc.value.http_status == 503


def test_unknown_usage_is_rejected(tmp_path):
    resolver = RegistryEvidenceVisibility(str(tmp_path / "missing.sqlite3"))

    with pytest.raises(EvidenceVisibilityError) as exc:
        resolver.visible_refs(actor_id=1, subject_id=2,
                              usage="publish_everything", gate=_gate())

    assert exc.value.code == "EVIDENCE_USAGE_INVALID"
    assert exc.value.http_status == 400


def test_static_visibility_is_explicit_fixture_only():
    resolver = StaticEvidenceVisibility(["local-pdf:a.pdf#p1", " "])
    assert resolver.visible_refs(
        actor_id=1, subject_id=2, usage="public_citation", gate=None
    ) == frozenset({"local-pdf:a.pdf#p1"})
