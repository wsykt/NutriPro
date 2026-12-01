"""候选修复：只能是声明式数据，不能是可执行补丁。

结构上的几条硬限制：

1. **字段白名单**：``patch`` / ``diff`` / ``code`` / ``script`` / ``command`` 等键
   出现即拒绝；payload 也只能出现该 kind 允许的字段。
2. **路径白名单**：``affected_paths`` 必须落在 ``ai_service/optimization/runtime/``，
   因此候选在物理上无法指向业务代码或评测集目录。
3. **创建即冻结评测集**：候选写入时记录评测集/阈值 SHA-256，
   之后评测集变动会导致评测与批准失败，而不是悄悄换题。
4. 创建只写 ``candidates/<id>.json`` 与台账，**绝不触碰任何业务文件**。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from .ledger import Ledger, new_id, now_iso, sha256_json

CANDIDATES_LEDGER = "candidates.jsonl"
RUNTIME_PREFIX = "ai_service/optimization/runtime/"

CANDIDATE_KINDS = (
    "declarative_rule",
    "knowledge_snippet",
    "data_mapping",
    "prompt_rule",
)

# 每种候选允许的 payload 字段（白名单）
PAYLOAD_FIELDS: Dict[str, set] = {
    "declarative_rule": {"parameters", "rule_text", "condition", "action"},
    "knowledge_snippet": {"text", "source_ref", "scope"},
    "data_mapping": {"field", "source_field", "transform", "unit"},
    "prompt_rule": {"instruction", "scope", "applies_to"},
}

FORBIDDEN_KEYS = {
    "patch",
    "diff",
    "code",
    "script",
    "exec",
    "shell",
    "command",
    "apply",
    "force",
    "skip",
    "auto",
    "sitecustomize",
}

MAX_TITLE = 200
MAX_RATIONALE = 4000
MAX_PATHS = 20


class CandidateRejected(ValueError):
    """候选不合法（含可执行内容 / 路径越界 / 未知 kind）。"""


def _walk_keys(value: Any, trail: str = "") -> Iterable[str]:
    if isinstance(value, Mapping):
        for key, sub in value.items():
            name = str(key)
            yield f"{trail}.{name}" if trail else name
            yield from _walk_keys(sub, f"{trail}.{name}" if trail else name)
    elif isinstance(value, (list, tuple)):
        for index, sub in enumerate(value):
            yield from _walk_keys(sub, f"{trail}[{index}]")


def validate_affected_paths(paths: Sequence[str]) -> List[str]:
    if not paths:
        raise CandidateRejected("候选必须声明 affected_paths（只能指向 runtime 配置）")
    if len(paths) > MAX_PATHS:
        raise CandidateRejected(f"affected_paths 超过上限 {MAX_PATHS}")
    normalized: List[str] = []
    for raw in paths:
        path = str(raw or "").strip().replace("\\", "/")
        if not path:
            raise CandidateRejected("affected_paths 含空路径")
        if not path.startswith(RUNTIME_PREFIX):
            raise CandidateRejected(
                f"候选只能影响 {RUNTIME_PREFIX}，收到: {path}（业务代码与评测集一律禁止）"
            )
        if ".." in path.split("/"):
            raise CandidateRejected(f"affected_paths 不允许出现 '..'：{path}")
        if path not in normalized:
            normalized.append(path)
    return normalized


def validate_payload(kind: str, payload: Mapping[str, Any]) -> Dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise CandidateRejected("payload 必须是对象")
    allowed = PAYLOAD_FIELDS[kind]
    for key in payload:
        if str(key) not in allowed:
            raise CandidateRejected(f"{kind} 不允许 payload 字段: {key}")
    for trail in _walk_keys(payload):
        leaf = trail.split(".")[-1].split("[")[0]
        if leaf in FORBIDDEN_KEYS:
            raise CandidateRejected(f"候选不得携带可执行/自动生效字段: {trail}")
    return dict(payload)


def compute_content_hash(candidate: Mapping[str, Any]) -> str:
    """候选内容哈希：只覆盖不可变声明部分，不含状态与时间戳。"""
    body = {
        "candidate_id": candidate.get("candidate_id"),
        "kind": candidate.get("kind"),
        "rule_id": candidate.get("rule_id"),
        "title": candidate.get("title"),
        "problem_type": candidate.get("problem_type"),
        "problem_ids": sorted(candidate.get("problem_ids") or []),
        "rationale": candidate.get("rationale"),
        "payload": candidate.get("payload") or {},
        "affected_paths": sorted(candidate.get("affected_paths") or []),
        "created_by": candidate.get("created_by"),
        "eval_suite_hash": candidate.get("eval_suite_hash"),
        "eval_thresholds_hash": candidate.get("eval_thresholds_hash"),
    }
    return sha256_json(body)


class CandidateStore:
    def __init__(self, ledger: Optional[Ledger] = None):
        self.ledger = ledger or Ledger()

    # ------------------------------------------------------------------
    def create(
        self,
        *,
        kind: str,
        rule_id: str,
        title: str,
        problem_type: str,
        problem_ids: Sequence[str],
        rationale: str,
        payload: Mapping[str, Any],
        affected_paths: Sequence[str],
        created_by: str,
        eval_suite_hash: str,
        eval_thresholds_hash: str,
    ) -> Dict[str, Any]:
        kind = str(kind or "").strip()
        if kind not in CANDIDATE_KINDS:
            raise CandidateRejected(f"未知候选 kind: {kind!r}")
        rule_id = str(rule_id or "").strip()
        if not rule_id:
            raise CandidateRejected("候选必须声明 rule_id")
        title = str(title or "").strip()
        if not title or len(title) > MAX_TITLE:
            raise CandidateRejected(f"候选 title 必填且不超过 {MAX_TITLE} 字符")
        rationale = str(rationale or "").strip()
        if not rationale or len(rationale) > MAX_RATIONALE:
            raise CandidateRejected(f"候选必须写 rationale（不超过 {MAX_RATIONALE} 字符）")
        problem_ids = [str(p).strip() for p in problem_ids if str(p).strip()]
        if not problem_ids:
            raise CandidateRejected("候选必须关联至少一个已登记问题 problem_id")
        created_by = str(created_by or "").strip()
        if not created_by:
            raise CandidateRejected("候选必须记录创建者 created_by")
        if not eval_suite_hash or not eval_thresholds_hash:
            raise CandidateRejected("候选创建时必须冻结评测集与阈值哈希")

        candidate = {
            "schema": "self-optimization-candidate-v1",
            "candidate_id": new_id("cand"),
            "kind": kind,
            "rule_id": rule_id,
            "title": title,
            "problem_type": str(problem_type or "").strip(),
            "problem_ids": problem_ids,
            "rationale": rationale,
            "payload": validate_payload(kind, payload),
            "affected_paths": validate_affected_paths(affected_paths),
            "created_by": created_by,
            "created_at": now_iso(),
            "eval_suite_hash": eval_suite_hash,
            "eval_thresholds_hash": eval_thresholds_hash,
            "status": "pending",
        }
        candidate["content_hash"] = compute_content_hash(candidate)
        self.ledger.write_json(
            f"candidates/{candidate['candidate_id']}.json", candidate
        )
        self.ledger.append(
            CANDIDATES_LEDGER,
            {
                "event": "created",
                "candidate_id": candidate["candidate_id"],
                "content_hash": candidate["content_hash"],
                "kind": kind,
                "rule_id": rule_id,
                "created_by": created_by,
                "status": "pending",
            },
        )
        return candidate

    # ------------------------------------------------------------------
    def load(self, candidate_id: str) -> Dict[str, Any]:
        payload = self.ledger.read_json(f"candidates/{candidate_id}.json")
        if payload is None:
            raise KeyError(f"候选不存在: {candidate_id}")
        actual = compute_content_hash(payload)
        if payload.get("content_hash") != actual:
            raise CandidateRejected(
                "候选文件被修改（content_hash 不一致），拒绝继续评测/批准"
            )
        return payload

    def list(self, *, status: Optional[str] = None) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        directory = self.ledger.path("candidates")
        for path in sorted(directory.glob("*.json")):
            try:
                payload = self.ledger.read_json(f"candidates/{path.name}")
            except Exception:
                continue
            if not isinstance(payload, Mapping):
                continue
            if status and payload.get("status") != status:
                continue
            items.append(dict(payload))
        return items

    def verify_unchanged(self, candidate_id: str) -> Dict[str, Any]:
        return self.load(candidate_id)
