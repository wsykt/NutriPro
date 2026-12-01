"""知识启用/撤回台账。

设计目标：

- **立即生效**：检索每次读取台账的最新状态，撤回后不再命中；
- **留痕**：每条事件记录 who / when / why / target / impact；
- **可恢复**：reinstate 追加一条事件，不删除历史；
- **可追溯**：旧文章影响面在撤回时扫描 checkpoint 并写入事件。

台账是 append-only JSONL，默认 ``data/knowledge_lifecycle.jsonl``。
"""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LEDGER_PATH = ROOT / "data" / "knowledge_lifecycle.jsonl"
SCHEMA = "knowledge-lifecycle-v1"

_ACTIONS = {"retract", "reinstate"}


def default_ledger_path() -> Path:
    return Path(os.getenv("KNOWLEDGE_LIFECYCLE_PATH", str(DEFAULT_LEDGER_PATH)))


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _clean(value: Any) -> str:
    return str(value or "").strip()


def normalize_target(target: Mapping[str, Any]) -> Dict[str, str]:
    if not isinstance(target, Mapping):
        raise ValueError("target 必须是对象")
    normalized = {
        "collection": _clean(target.get("collection")),
        "document_id": _clean(target.get("document_id")),
        "source": _clean(target.get("source")),
        "chunk_id": _clean(target.get("chunk_id")),
    }
    if not any(normalized[k] for k in ("document_id", "source", "chunk_id")):
        raise ValueError("target 至少需要 document_id / source / chunk_id 之一")
    return {k: v for k, v in normalized.items() if v}


def _target_key(target: Mapping[str, Any]) -> str:
    return json.dumps(dict(target), ensure_ascii=False, sort_keys=True)


def _source_components(source: Any) -> List[str]:
    text = _clean(source)
    if not text:
        return []
    import re

    return [part.strip() for part in re.split(r"[;；]", text) if part.strip()]


def _target_matches(
    target: Mapping[str, Any],
    metadata: Optional[Mapping[str, Any]],
    collection: str,
    document_id: str,
) -> bool:
    meta: Mapping[str, Any] = metadata or {}
    collection = collection or _clean(meta.get("_collection") or meta.get("collection"))
    document_id = document_id or _clean(
        meta.get("_document_id") or meta.get("document_id") or meta.get("id")
    )

    if target.get("collection") and collection != target["collection"]:
        return False

    if target.get("document_id"):
        candidates = {
            document_id,
            _clean(meta.get("_document_id")),
            _clean(meta.get("document_id")),
            _clean(meta.get("id")),
        }
        if target["document_id"] not in candidates:
            return False

    if target.get("chunk_id"):
        candidates = {_clean(meta.get("chunk_id")), _clean(meta.get("_chunk_id"))}
        if target["chunk_id"] not in candidates:
            return False

    if target.get("source"):
        source = _clean(meta.get("source"))
        if target["source"] != source and target["source"] not in _source_components(source):
            return False

    return True


def load_events(path: Optional[str | Path] = None) -> List[Dict[str, Any]]:
    p = Path(path) if path else default_ledger_path()
    if not p.exists():
        return []
    text = p.read_text(encoding="utf-8").strip()
    if not text:
        return []
    if p.suffix.lower() == ".json":
        data = json.loads(text)
        events = data.get("events") if isinstance(data, dict) else data
        return [dict(e) for e in (events or []) if isinstance(e, Mapping)]
    events = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        item = json.loads(line)
        if isinstance(item, Mapping):
            events.append(dict(item))
    return events


def active_retractions(path: Optional[str | Path] = None) -> List[Dict[str, Any]]:
    """按事件顺序回放，返回当前仍处于撤回状态的事件。"""
    active: Dict[str, Dict[str, Any]] = {}
    for event in load_events(path):
        action = str(event.get("event") or event.get("action") or "")
        if action not in _ACTIONS:
            continue
        try:
            target = normalize_target(event.get("target") or {})
        except ValueError:
            continue
        key = _target_key(target)
        if action == "retract":
            active[key] = event
        else:
            active.pop(key, None)
    return list(active.values())


def append_event(
    *,
    action: str,
    target: Mapping[str, Any],
    actor: str,
    reason: str,
    at: Optional[str] = None,
    impact: Optional[Mapping[str, Any]] = None,
    path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    action = _clean(action)
    if action not in _ACTIONS:
        raise ValueError(f"未知动作: {action}")
    actor = _clean(actor)
    reason = _clean(reason)
    if not actor:
        raise ValueError("撤回/恢复必须记录操作人 actor")
    if not reason:
        raise ValueError("撤回/恢复必须记录原因 reason")

    normalized = normalize_target(target)
    event = {
        "schema": SCHEMA,
        "event_id": uuid.uuid4().hex[:16],
        "event": action,
        "target": normalized,
        "actor": actor,
        "reason": reason,
        "at": at or now_iso(),
    }
    if impact is not None:
        event["impact"] = dict(impact)

    p = Path(path) if path else default_ledger_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, ensure_ascii=False)
    with open(p, "a", encoding="utf-8") as f:
        f.write(line + "\n")
        f.flush()
        os.fsync(f.fileno())
    return event


class KnowledgeLifecycle:
    """带文件变更检测的台账视图，检索热路径可安全复用。"""

    def __init__(self, path: Optional[str | Path] = None):
        self.path = Path(path) if path else default_ledger_path()
        self._lock = threading.Lock()
        self._cache_key: Optional[Tuple[int, int]] = None
        self._active: List[Dict[str, Any]] = []

    def _refresh(self) -> None:
        try:
            st = self.path.stat()
            key = (st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            key = (0, 0)
        with self._lock:
            if key == self._cache_key:
                return
            self._active = active_retractions(self.path) if key != (0, 0) else []
            self._cache_key = key

    def active(self) -> List[Dict[str, Any]]:
        self._refresh()
        return list(self._active)

    def invalidate(self) -> None:
        with self._lock:
            self._cache_key = None

    def decision(
        self,
        *,
        metadata: Optional[Mapping[str, Any]] = None,
        collection: str = "",
        document_id: str = "",
    ) -> Optional[Dict[str, Any]]:
        self._refresh()
        for event in self._active:
            if _target_matches(event.get("target") or {}, metadata, collection, document_id):
                return event
        return None

    def is_retracted(
        self,
        *,
        metadata: Optional[Mapping[str, Any]] = None,
        collection: str = "",
        document_id: str = "",
    ) -> bool:
        return self.decision(
            metadata=metadata, collection=collection, document_id=document_id
        ) is not None

    def retract(
        self,
        *,
        target: Mapping[str, Any],
        actor: str,
        reason: str,
        impact: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        event = append_event(
            action="retract",
            target=target,
            actor=actor,
            reason=reason,
            impact=impact,
            path=self.path,
        )
        self.invalidate()
        return event

    def reinstate(
        self, *, target: Mapping[str, Any], actor: str, reason: str
    ) -> Dict[str, Any]:
        event = append_event(
            action="reinstate",
            target=target,
            actor=actor,
            reason=reason,
            path=self.path,
        )
        self.invalidate()
        return event


_DEFAULT_LIFECYCLE: Optional[KnowledgeLifecycle] = None
_DEFAULT_LIFECYCLE_KEY: Optional[str] = None


def get_lifecycle(path: Optional[str | Path] = None) -> KnowledgeLifecycle:
    """返回默认台账视图；显式 path 时返回独立实例。"""
    global _DEFAULT_LIFECYCLE, _DEFAULT_LIFECYCLE_KEY
    if path is not None:
        return KnowledgeLifecycle(path)
    key = str(default_ledger_path().resolve())
    if _DEFAULT_LIFECYCLE is None or _DEFAULT_LIFECYCLE_KEY != key:
        _DEFAULT_LIFECYCLE = KnowledgeLifecycle()
        _DEFAULT_LIFECYCLE_KEY = key
    return _DEFAULT_LIFECYCLE


# ---------------------------------------------------------------------------
# 旧文章影响面扫描
# ---------------------------------------------------------------------------

_ARTICLE_FILES = ("validated-result.json", "result.json", "inputs.json", "plan.json")


def _iter_article_payloads(roots: Iterable[Path]):
    for root in roots:
        if not root.exists():
            continue
        for name in _ARTICLE_FILES:
            for file in root.rglob(name):
                try:
                    yield file, json.loads(file.read_text(encoding="utf-8"))
                except Exception:
                    continue


def _cards_from_payload(payload: Any) -> List[Dict[str, Any]]:
    if not isinstance(payload, Mapping):
        return []
    evidence = payload.get("evidence")
    if isinstance(evidence, Mapping):
        cards = evidence.get("kb_cards")
        if isinstance(cards, list):
            return [dict(c) for c in cards if isinstance(c, Mapping)]
    cards = payload.get("kb_cards")
    if isinstance(cards, list):
        return [dict(c) for c in cards if isinstance(c, Mapping)]
    return []


def scan_article_impact(
    targets: Iterable[Mapping[str, Any]],
    *,
    roots: Optional[Iterable[str | Path]] = None,
    max_results: int = 200,
) -> List[Dict[str, Any]]:
    """扫描文章 checkpoint，找出引用目标知识的旧文章。

    说明：2026-11-14 之后生成的 checkpoint 才带 ``document_id``；
    更早的文章只能按 ``card_id`` / ``source_channel`` 粗匹配。
    """
    normalized_targets = [normalize_target(t) for t in targets]
    search_roots = (
        [Path(r) for r in roots]
        if roots is not None
        else [ROOT / "test_results" / "v32_pipeline"]
    )

    found: List[Dict[str, Any]] = []
    seen = set()
    for file, payload in _iter_article_payloads(search_roots):
        article = (
            payload.get("output_file")
            or payload.get("article_path")
            or payload.get("checkpoint_id")
            or str(file)
        )
        for card in _cards_from_payload(payload):
            card_doc = _clean(
                card.get("document_id") or card.get("chunk_id") or card.get("card_id")
            )
            card_source = _clean(card.get("source") or card.get("source_channel"))
            for target in normalized_targets:
                matched = False
                if target.get("document_id") and card_doc == target["document_id"]:
                    matched = True
                if target.get("source"):
                    if target["source"] == card_source or target["source"] in _source_components(card_source):
                        matched = True
                if not matched:
                    continue
                key = (str(article), card_doc, card_source)
                if key in seen:
                    continue
                seen.add(key)
                found.append(
                    {
                        "article": str(article),
                        "checkpoint": str(file),
                        "card_id": card.get("card_id"),
                        "document_id": card.get("document_id"),
                        "source": card_source,
                        "title": card.get("title"),
                        "matched_target": target,
                    }
                )
                if len(found) >= max_results:
                    return found
    return found
