# -*- coding: utf-8 -*-
"""个人数据上下文适配器（context）。

复用落点（全部真实存在，本文件不含取数、冲突裁决、渲染算法）：
- ``agent.data_tools.resolve_query``                 问句 → 取数意图
- ``agent.data_tools.build_personal_data_context``   按意图取数并渲染事实块
- ``agent.data_tools.user_profile``                  完整档案（过敏/忌口在此）
- ``services.subject_facts.load_subject_facts``       按用途白名单加载档案+已确认记忆
- ``context.trust.build_envelope``                   四层信封 + 冲突裁决 + 缺失声明
- ``memory.store.MemoryStore.active_for``            热层记忆
- ``memory.store.MemoryStore.blocks_for``            冷层主题块
- ``memory.retrieval.select_blocks``                 按问句选块

本适配器不发起模型调用，也不写任何存储；只把"这次回答能依据哪些事实、
哪些事实互相冲突、哪些取不到"整理成可审计的清单。
"""

from __future__ import annotations

from typing import Any, Dict, List

from agent.team.roles.personal.adapters import (
    envelope, require_text, result_block, subject_id,
)

ROLE_ID = "context"


def run(inputs: Dict[str, Any], ctx: Dict[str, Any] | None = None) -> Dict[str, Any]:
    if str(inputs.get("scope") or "") == "profile_only":
        return _profile_only(inputs, ctx)

    from agent.data_tools import (
        build_personal_data_context, resolve_query, user_profile,
    )
    from context.trust import build_envelope
    from memory.retrieval import select_blocks
    from memory.store import MemoryStore

    question = require_text(inputs, "question", "question")
    uid = subject_id(inputs, ctx)
    memory_limit = max(1, min(int(inputs.get("memory_limit") or 6), 20))

    intents = resolve_query(question)
    personal = build_personal_data_context(uid, question)
    profile = user_profile(uid)

    store = MemoryStore()
    memories = store.active_for(uid, limit=memory_limit)
    blocks = select_blocks(question, store.blocks_for(uid), top_k=2)

    built = build_envelope(user_id=uid, message=question,
                           user_profile=profile, personal=personal)
    conflicts = [item.to_dict() for item in built.resolve()]
    snapshot = built.to_dict()

    failed = list((personal or {}).get("failed") or [])
    missing: List[Dict[str, Any]] = [
        {"kind": "personal_data", "key": key, "reason": "fetch_failed"}
        for key in failed
    ]
    if personal is None:
        missing.append({"kind": "personal_data", "key": "all",
                        "reason": "question_not_about_personal_data"})
    if profile is None:
        missing.append({"kind": "profile", "key": "user_profile",
                        "reason": "fetch_failed"})

    issues = [f"档案与记录在 {item['key']} 上不一致"
              for item in snapshot.get("conflicts") or []]
    evidence = [
        {"ref": f"memory:{item.get('id')}", "kind": "memory",
         "text": str(item.get("content") or "")}
        for item in memories
    ]

    degraded = bool((personal or {}).get("degraded"))
    output = {
        **result_block(
            status="complete" if (profile or personal) and not degraded else "partial",
            evidence_refs=evidence,
            missing=missing,
            issues=issues,
            publication_allowed=False,
        ),
        "question": question,
        "intents": intents,
        "personal_data": _personal_summary(personal),
        "context_envelope": snapshot,
        "conflicts": conflicts,
        "memories": [
            {"id": item.get("id"), "kind": item.get("kind"),
             "content": item.get("content"), "status": item.get("status")}
            for item in memories
        ],
        "memory_blocks": [
            {"block_id": block.get("block_id"), "topic": block.get("topic"),
             "summary": block.get("summary")}
            for block in blocks
        ],
        "degraded": bool(personal and personal.get("degraded")),
        "used_purpose": str(inputs.get("usage") or "assist_explanation"),
    }
    notes = ["context 只读：不写库、不写记忆、不发起模型调用"]
    if conflicts:
        notes.append(f"检出 {len(conflicts)} 处冲突，已留给上游决定是否向用户确认")
    if failed:
        notes.append("取数失败项：" + "、".join(failed))
    return envelope(ROLE_ID, output, tokens=0, calls=0, notes=notes)


def _profile_only(inputs: Dict[str, Any],
                  ctx: Dict[str, Any] | None) -> Dict[str, Any]:
    """按需加载建议链事实：白名单档案字段 + 已确认记忆（只读）。

    产物是下游唯一的结构化事实来源：``diet_plan`` 直接消费它，不再靠
    ``profile_digest`` 指纹；服务端安全判定另行读档案 + 已确认记忆。
    """

    from services.subject_facts import PURPOSE_DIET_ADVICE, load_subject_facts

    uid = subject_id(inputs, ctx)
    purpose = str(inputs.get("facts_purpose") or PURPOSE_DIET_ADVICE)
    facts = load_subject_facts(uid, purpose)
    missing: List[Dict[str, Any]] = list(facts.get("missing") or [])
    if not facts.get("profile_read_ok"):
        missing.insert(0, {"kind": "profile", "key": "user_profile",
                           "reason": "fetch_failed",
                           "note": "档案读取失败，不能推断用户没有过敏或疾病"})

    output = {
        **result_block(
            status="complete" if facts.get("read_ok") else "partial",
            missing=missing,
            issues=[],
            publication_allowed=False,
        ),
        "scope": "profile_only",
        "profile_present": bool(facts.get("profile_read_ok")),
        # 旧字段保留：只投影白名单内的档案值，供页面/日志粗看。
        "profile": facts.get("profile") or None,
        "subject_facts": facts,
        "used_purpose": str(inputs.get("usage") or "diet_advice_safety"),
    }
    notes = ["context 只读：不读饮食历史、不发起模型调用、不写任何存储"]
    notes.append("事实按用途白名单加载：" + "、".join(
        sorted((facts.get("fields") or {}).keys())))
    notes.append("已确认记忆参与事实加载，来源与档案分栏标注")
    if not facts.get("profile_read_ok"):
        notes.append("档案读取失败：不得据此推断用户没有过敏或没有疾病")
    elif facts.get("missing"):
        notes.append("有未填写项：" + "、".join(
            item.get("label") or item.get("key") or ""
            for item in facts["missing"]))
    return envelope(ROLE_ID, output, tokens=0, calls=0, notes=notes)


def _personal_summary(personal: Dict[str, Any] | None) -> Dict[str, Any] | None:
    """只保留可审计字段；不复制 data_tools 的渲染结果。"""

    if not personal:
        return None
    return {
        "kind": personal.get("kind"),
        "kinds": personal.get("kinds"),
        "window": personal.get("window"),
        "text": personal.get("text"),
        "pure_lookup": personal.get("pure_lookup"),
        "degraded": personal.get("degraded"),
        "failed": personal.get("failed") or [],
    }
