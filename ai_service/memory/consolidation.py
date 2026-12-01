# -*- coding: utf-8 -*-
"""记忆 V2.2：惰性归并（2026-10-16）。

问题
----
V2.1（划块 + 热冷分层）解决了「注入哪几条」，但记忆本身会随时间越积越多
（单用户 >20 条）。不相关记忆虽已被分层挡住，总条数膨胀仍会带来：
- 检索/维护成本线性上升；
- 偶尔的相关块变重、噪声上升。

方案（保持 V2.1 不动，叠加一层归并）
------------------------------------
单用户**活跃记忆数超过阈值**（默认 20，``MEMORY_V2_CONSOLIDATE_THRESHOLD``）
才触发归并；阈值以下完全不触发（零成本、零风险）。

归并规则：
- 按「主题 × 类型」聚类（复用 ``MemoryStore.topic_of``，与 V2.1 同口径）；
- **只合并非安全类**（preference / habit / goal）—— constraint（过敏/忌口）
  与 health（慢病/确诊）属于安全关键，**绝不自动归并或退休**，避免误删；
- 每条簇优先用 LLM 生成简洁摘要（``llm_summarizer``）；LLM 不可用则退化到
  确定性兜底（同主题条目拼接成一条）；
- 先写摘要记忆、再退休被合并的原始条目（顺序保证：摘要落库成功才退休，
  任一步失败都不丢数据）。

触发点
------
``maybe_consolidate(user_id)`` 在 ``routers.chat._ingest_memory`` 沉淀记忆后调用
（best-effort、失败静默，不阻断对话）；也供定时任务（如每日 selfcheck）调用。
"""

import logging

from config.settings import settings
from . import store as _store
from .store import STATUS_ACTIVE

logger = logging.getLogger(__name__)

# 主题 → 中文标签（用于摘要句前缀）
_TOPIC_LABELS = {
    "goal": "目标",
    "health": "健康",
    "exercise": "运动",
    "diet": "饮食偏好",
    "routine": "作息习惯",
    "general": "其他偏好",
}
# 安全关键类型：绝不参与自动归并（过敏/忌口/慢病/确诊）
_SAFE_KINDS = ("constraint", "health")


def should_consolidate(user_id, threshold: int = None) -> bool:
    """单用户活跃记忆数是否超过归并阈值。"""
    if not getattr(settings, "MEMORY_V2_ENABLED", True):
        return False
    if user_id in (None, "", 0):
        return False
    thr = threshold if threshold is not None else settings.MEMORY_V2_CONSOLIDATE_THRESHOLD
    try:
        active = _store.memory_store.list(user_id, status=STATUS_ACTIVE, limit=200)
    except Exception:
        return False
    return len(active) > thr


def dry_run(user_id, threshold: int = None) -> dict:
    """只读统计：是否达到归并阈值、活跃记忆条数（**不写库、不退休任何记忆**）。

    P0 止损：``MEMORY_AUTO_CONSOLIDATE`` 关闭时由 ``_ingest_memory`` 调用，
    保留"本该归并多少"的可见性，同时确保零写入。
    """
    if not getattr(settings, "MEMORY_V2_ENABLED", True):
        return {"would_consolidate": False, "reason": "v2_disabled"}
    if user_id in (None, "", 0):
        return {"would_consolidate": False, "reason": "no_user"}
    thr = threshold if threshold is not None else settings.MEMORY_V2_CONSOLIDATE_THRESHOLD
    try:
        active = _store.memory_store.list(user_id, status=STATUS_ACTIVE, limit=200)
    except Exception:
        return {"would_consolidate": False, "reason": "store_unavailable"}
    return {"would_consolidate": len(active) > thr,
            "active": len(active), "threshold": thr}


def _summary_for_topic(topic: str, contents: list, summarizer=None) -> str:
    """生成一条簇摘要。优先 LLM，失败退化到确定性拼接。"""
    if summarizer:
        try:
            s = summarizer(topic, contents)
            if s and str(s).strip():
                return str(s).strip()
        except Exception:
            pass
    # 确定性兜底：同主题条目拼接成一条（≥2 条才有归并意义）
    if len(contents) >= 2:
        return f"{_TOPIC_LABELS.get(topic, '其他偏好')}：{'；'.join(contents)}"
    return ""


def llm_summarizer(topic: str, contents: list) -> str:
    """用云端 LLM 把同主题记忆压成一条 ≤60 字摘要。失败返回空（走兜底）。"""
    try:
        from llm.router import llm
        prompt = (
            "请把以下关于用户同一主题的记忆合并成一条简洁、无重复的陈述，"
            "保留关键事实，不超过 60 字。主题："
            f"{_TOPIC_LABELS.get(topic, '偏好')}。\n"
            + "\n".join(f"- {c}" for c in contents)
        )
        text = llm.chat(prompt, mode="cloud")
        return (text or "").strip()
    except Exception as e:
        logger.debug("记忆 LLM 摘要失败，走兜底：%s", e)
        return ""


def consolidate_user(user_id, *, summarizer=None, threshold: int = None) -> dict:
    """对单用户执行一次归并（幂等；先写摘要再退休原件）。

    返回统计 dict；任何异常都返回带 ``error`` 的结构（不抛出）。
    """
    result = {"skipped": False, "clusters_merged": 0, "created": 0, "retired": 0}
    try:
        if not getattr(settings, "MEMORY_V2_ENABLED", True):
            return {"skipped": True, "reason": "v2_disabled"}
        store = _store.memory_store
        thr = threshold if threshold is not None else settings.MEMORY_V2_CONSOLIDATE_THRESHOLD
        active = store.list(user_id, status=STATUS_ACTIVE, limit=200)
        if len(active) <= thr:
            return {"skipped": True, "reason": "under_threshold", "active": len(active)}

        # 按「主题 × 类型」聚类，排除安全关键类型
        clusters: dict = {}
        for m in active:
            kind = m.get("kind")
            if kind in _SAFE_KINDS:
                continue
            topic = store.topic_of(m.get("content") or "", kind or "")
            clusters.setdefault((topic, kind), []).append(m)

        for (topic, kind), items in clusters.items():
            if len(items) < 2:
                continue
            # 去重
            seen, contents = set(), []
            for it in items:
                c = (it.get("content") or "").strip()
                if c and c not in seen:
                    seen.add(c)
                    contents.append(c)
            if len(contents) < 2:
                continue
            summary = _summary_for_topic(topic, contents, summarizer)
            if not summary:
                continue
            # 先写摘要记忆；写入失败则跳过本簇（绝不冒险退休原件）
            new_m = store.add(user_id, summary, kind, source="consolidation",
                              confidence=0.7)
            if not new_m:
                continue
            result["created"] += 1
            # 摘要已落库，再退休被合并的原条目
            for it in items:
                if store.retire(it["id"]):
                    result["retired"] += 1
            result["clusters_merged"] += 1
        return result
    except Exception as e:
        logger.debug("记忆归并执行异常：%s", e)
        result["error"] = str(e)
        return result


def maybe_consolidate(user_id, *, summarizer=None, threshold: int = None) -> dict:
    """阈值守门 + 最佳努力调用。在 ``_ingest_memory`` 后调用（失败静默）。

    ``threshold`` 不传则用 ``settings.MEMORY_V2_CONSOLIDATE_THRESHOLD``。

    返回 ``consolidate_user`` 的统计 dict；未触发或异常时返回空 dict
    （调用方可据此把合并数写进 trace，但不依赖它）。
    """
    if not should_consolidate(user_id, threshold=threshold):
        return {}
    try:
        # 默认用 LLM 摘要（失败自动退化到确定性兜底）
        return consolidate_user(user_id, summarizer=summarizer or llm_summarizer,
                                threshold=threshold)
    except Exception as e:
        logger.debug("记忆归并跳过：%s", e)
        return {}
