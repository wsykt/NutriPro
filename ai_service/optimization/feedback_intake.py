"""反馈入库与问题分布查询。

写的是"问题事件"而不是"最终问题行"：同一去重键的重复反馈追加一条
``merged`` 事件，查询时回放得到 occurrence、首末时间与全部证据。
这样既保持 append-only，又能回答"某类问题这段时间出现了多少次"。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from .ledger import Ledger, new_id, now_iso
from .taxonomy import dedup_key, normalize_problem

PROBLEMS_LEDGER = "problems.jsonl"


class FeedbackIntake:
    def __init__(self, ledger: Optional[Ledger] = None):
        self.ledger = ledger or Ledger()

    # ------------------------------------------------------------------
    def record(
        self,
        *,
        problem_type: str,
        version: str,
        evidence: Sequence[Any],
        failure_code: str = "",
        source: str = "",
        note: str = "",
    ) -> Dict[str, Any]:
        problem = normalize_problem(
            problem_type=problem_type,
            version=version,
            evidence=evidence,
            failure_code=failure_code,
            source=source,
            note=note,
        )
        key = dedup_key(problem["problem_type"], problem["version"], problem["failure_code"])
        existing = self._aggregate().get(key)
        event = "merged" if existing else "recorded"
        record = {
            "event": event,
            "problem_id": existing["problem_id"] if existing else new_id("prob"),
            "dedup_key": key,
            "problem_type": problem["problem_type"],
            "version": problem["version"],
            "failure_code": problem["failure_code"],
            "source": problem["source"],
            "note": problem["note"],
            "evidence": problem["evidence"],
            "occurrence": 1,
        }
        return self.ledger.append(PROBLEMS_LEDGER, record)

    # ------------------------------------------------------------------
    def _aggregate(self) -> Dict[str, Dict[str, Any]]:
        aggregated: Dict[str, Dict[str, Any]] = {}
        for event in self.ledger.read(PROBLEMS_LEDGER):
            key = str(event.get("dedup_key") or "")
            if not key:
                continue
            if key not in aggregated:
                aggregated[key] = {
                    "problem_id": event.get("problem_id"),
                    "problem_type": event.get("problem_type"),
                    "version": event.get("version"),
                    "failure_code": event.get("failure_code", ""),
                    "occurrence": 0,
                    "evidence": [],
                    "sources": [],
                    "first_seen": event.get("at"),
                    "last_seen": event.get("at"),
                }
            item = aggregated[key]
            item["occurrence"] += int(event.get("occurrence") or 1)
            item["evidence"].extend(event.get("evidence") or [])
            source = str(event.get("source") or "")
            if source and source not in item["sources"]:
                item["sources"].append(source)
            item["last_seen"] = event.get("at") or item["last_seen"]
        return aggregated

    def list(
        self,
        *,
        problem_type: Optional[str] = None,
        version: Optional[str] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        items = list(self._aggregate().values())
        if problem_type:
            items = [i for i in items if i["problem_type"] == problem_type]
        if version:
            items = [i for i in items if i["version"] == version]
        if since:
            items = [i for i in items if str(i["last_seen"] or "") >= since]
        if until:
            items = [i for i in items if str(i["first_seen"] or "") <= until]
        return sorted(items, key=lambda i: (str(i["last_seen"] or ""), i["problem_id"] or ""))

    def get(self, problem_id: str) -> Optional[Dict[str, Any]]:
        for item in self._aggregate().values():
            if item["problem_id"] == problem_id:
                return item
        return None

    # ------------------------------------------------------------------
    def stats(
        self,
        *,
        problem_type: Optional[str] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
    ) -> Dict[str, Any]:
        items = self.list(problem_type=problem_type, since=since, until=until)
        by_type: Dict[str, int] = {}
        by_version: Dict[str, int] = {}
        by_evidence_kind: Dict[str, int] = {}
        for item in items:
            ptype = str(item["problem_type"])
            by_type[ptype] = by_type.get(ptype, 0) + int(item["occurrence"])
            ver = str(item["version"])
            by_version[ver] = by_version.get(ver, 0) + int(item["occurrence"])
            for ev in item["evidence"]:
                kind = str((ev or {}).get("kind") or "unknown")
                by_evidence_kind[kind] = by_evidence_kind.get(kind, 0) + 1
        return {
            "generated_at": now_iso(),
            "window": {"since": since, "until": until},
            "problems": len(items),
            "occurrences": sum(int(i["occurrence"]) for i in items),
            "by_type": dict(sorted(by_type.items())),
            "by_version": dict(sorted(by_version.items())),
            "by_evidence_kind": dict(sorted(by_evidence_kind.items())),
            "items": [
                {
                    "problem_id": i["problem_id"],
                    "problem_type": i["problem_type"],
                    "version": i["version"],
                    "failure_code": i["failure_code"],
                    "occurrence": i["occurrence"],
                    "evidence_count": len(i["evidence"]),
                    "first_seen": i["first_seen"],
                    "last_seen": i["last_seen"],
                }
                for i in items
            ],
        }
