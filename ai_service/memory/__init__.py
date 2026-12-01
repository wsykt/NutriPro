# -*- coding: utf-8 -*-
"""长期记忆（P2）：跨会话沉淀"用户是谁"，供 prompt 注入。

文件分工
--------
- ``store.py``      ：SQLite 存储（去重 / 退休 / 命中计数 / 统计）
- ``extractor.py``  ：规则抽取（高置信、可测试、零模型成本）
- 本模块 ``injection_block()``：召回合成的注入块

与飞轮的分工（重要，避免混淆）
------------------------------
- 飞轮记"**答案好不好**"（评审沉淀的优质样本，服务生成质量）；
- 记忆记"**用户是谁**"（偏好/禁忌/习惯/目标，服务个性化）。

叠加价值：飞轮样本未来可带"用户画像快照"，偏好对/微调阶段的上下文
更完整 —— 这也是先做记忆、再谈飞轮二/三级的原因。

注入纪律
--------
- A（本地改写）/ C（云端生成）两条 prompt 路径共用同一入口
  （``mode_router._build_trusted_user_context`` → ``context.trust.build_router_context``；
  旧入口 ``_compute_user_derived_context`` 作为分层失败时的回退）；
- 开关关闭 / 无记忆 / 任何异常 → 空串（记忆是增益，不是依赖）；
- 注入条数有上限（MEMORY_MAX_INJECT），防 prompt 膨胀；
- **召回留痕**：命中条数写 trace（``memory_injected``），与抽取侧
  （``memory_extracted``）对账，与飞轮 flywheel_* 同口径。
"""

import logging
from typing import List

from config.settings import settings
from . import store as _store
from .extractor import (  # noqa: F401
    apply_revocations,
    detect_revocations,
    extract,
    extract_and_store,
)
from .store import (  # noqa: F401
    KIND_CONSTRAINT,
    KIND_GOAL,
    KIND_HABIT,
    KIND_HEALTH,
    KIND_PREFERENCE,
    KIND_LABELS,
    KINDS,
    STATUS_ACTIVE,
    STATUS_RETIRED,
    MemoryStore,
)

logger = logging.getLogger(__name__)

# 注入优先级：安全相关先行。全量注入有上限时，绝不让一条新习惯
# 把一条老过敏/慢病挤出 prompt（注入面 = 安全面）。
_KIND_PRIORITY = {
    KIND_CONSTRAINT: 0,
    KIND_HEALTH: 1,
    KIND_GOAL: 2,
    KIND_PREFERENCE: 3,
    KIND_HABIT: 4,
}
# 预取倍数：先按时间取 limit*3 条候选，再按优先级截 top-limit，
# 避免"最近的习惯挤掉最老的禁忌"。
_FETCH_FACTOR = 3


def injection_block(user_id, limit: int = None, question: str = "") -> str:
    """召回该用户的有效记忆，合成可拼入 prompt 的文本块（V2.1 热冷分层）。

    两层策略（与 few-shot 的 ``recall_for_injection`` 同构：都是"按需召回"）：

    - **热层**：近 ``MEMORY_HOT_DAYS`` 天沉淀的、或历史命中 ≥ ``MEMORY_HOT_HITS``
      次的记忆 —— 无条件注入（最近聊过的、常被用上的，几乎总是相关）；
    - **冷层**：其余记忆按主题**分块**，只对本次 ``question`` 检索 top-k 个块。
      仅当记忆条数超过 ``MEMORY_COLD_MIN`` 才启用 —— 记忆少时全量注入更准，
      检索反而可能漏（这也是保留 v1.1 等价路径的原因）。

    降级纪律：开关关闭 / 无 user_id / 无记忆 / 冷检索零命中 / 任何异常 →
    空串或退回 v1.1 全量注入。记忆是增益，不是依赖。

    命中写 trace（``memory_injected`` / ``memory_mode`` / ``memory_hot`` /
    ``memory_cold_blocks``），失败静默（观测不得影响业务）。
    """
    try:
        if not getattr(settings, "MEMORY_ENABLED", True):
            return ""
        uid = str(user_id).strip() if user_id is not None else ""
        if not uid or uid == "0":
            return ""
        limit = limit or int(getattr(settings, "MEMORY_MAX_INJECT", 6))
        # 候选池：取足够量再筛选（与 v1.1 同口径，避免"最近的习惯挤掉老禁忌"）
        items = _store.memory_store.active_for(uid, limit=limit * _FETCH_FACTOR)
        if not items:
            return ""

        cold_blocks: List[str] = []
        cold_min = int(getattr(settings, "MEMORY_COLD_MIN", 8))
        # 冷层启用条件：记忆量过了阈值 **且** 有本次问题可检索。
        # 不满足（记忆少 / 无问题 / 开关关）→ 走 v1.1 全量+优先级截断，
        # 这是等价路径：语义与 V2 上线前完全一致（一键回滚即回到它）。
        cold_on = (bool(getattr(settings, "MEMORY_V2_ENABLED", True))
                   and len(items) >= cold_min and bool(question))
        if not cold_on:
            items.sort(key=lambda it: _KIND_PRIORITY.get(it["kind"], 9))
            return _compose(uid, items[:limit], mode="full", limit=limit)

        # 安全底线：禁忌/健康**无条件全注**（不受热冷分层影响）。
        # 反例：用户花生过敏，问"推荐个菜谱" —— 问题里没提过敏，冷层检索
        # 不会召回 health 块，热层又可能被新习惯挤掉 → 记忆静默失效，
        # 这是最危险的失效模式。安全类记忆宁可多占一两个位置。
        # 预算分配（2026-10-16 改，见下）：
        # 旧算法 `safety_cap = max(2, limit - 3)` 再 `hot_budget = limit - len(picked) - 1`，
        # 实测 limit=6 时安全层吃 3、热层吃 2，**冷层只剩 1 个位置**；而
        # `block_memories` 取块内 kind 优先级首条（constraint/health 优先），
        # 那一条几乎必然已被安全层选走 → `fresh` 空 → 冷层空转。
        # 改法：**冷层优先预留**固定位置（MEMORY_COLD_RESERVE，默认 2），
        # 安全层与热层瓜分剩下的 `limit - reserve`。冷层是"按需召回"，
        # 没预算等于白做；安全层仍由 `_pick_safety` 的下限 1 条保底。
        reserve = max(1, int(getattr(settings, "MEMORY_COLD_RESERVE", 2)))
        reserve = min(reserve, max(1, limit - 1))  # 至少给安全层留1 位
        safety_budget = max(1, limit - reserve)
        picked = _pick_safety(items, cap=safety_budget)
        used = {it["id"] for it in picked}
        hot_budget = max(0, limit - len(picked) - reserve)  # 冷层预留不被热层侵占
        hot = _pick_hot([it for it in items if it["id"] not in used],
                        hot_max=max(0, min(
                            int(getattr(settings, "MEMORY_HOT_MAX", 3)),
                            hot_budget)))
        picked += hot
        used.update(it["id"] for it in hot)

        from .retrieval import (block_memories, index_memories,
                                select_blocks)
        blocks = _store.memory_store.blocks_for(uid)
        idx = index_memories(items)
        # 候选块取 top_k 的 3 倍：得分高的块可能整块都已被安全/热层注入，
        # 只取 top_k 会"一个都没补上"，按需检索等于空转。
        candidates = select_blocks(
            question, blocks,
            top_k=int(getattr(settings, "MEMORY_COLD_BLOCKS", 2)) * 3)
        hit_blocks = []
        for b, _score in candidates:
            if len(picked) >= limit:
                break
            room = limit - len(picked)
            fresh = [it for it in block_memories(b, idx, limit=room,
                                                 exclude=used)
                     if it["id"] not in used]
            if not fresh:
                continue  # 这块全被上层选中过了，跳过让位给下一块
            picked.extend(fresh)
            used.update(it["id"] for it in fresh)
            hit_blocks.append(b)
            cold_blocks.append(str(b.get("topic") or ""))
        if hit_blocks:
            _store.memory_store.touch_blocks(
                [str(b.get("id")) for b in hit_blocks])

        if not picked:  # 冷检索零命中 → 退回全量，绝不让记忆"凭空消失"
            return _compose(uid, items[:limit], mode="full", limit=limit)

        # 安全相关先行：热冷合并后再按优先级排一次
        picked.sort(key=lambda it: _KIND_PRIORITY.get(it["kind"], 9))
        return _compose(uid, picked[:limit], mode="hot_cold",
                        limit=limit, hot=len(hot),
                        cold_blocks=",".join(x for x in cold_blocks if x))
    except Exception as e:
        # V2 出任何问题都退回 v1.1 全量注入（记忆不该因为检索层故障而消失）
        logger.info("记忆 V2.1 检索失败，退回全量注入: %s", e)
        try:
            items = _store.memory_store.active_for(uid, limit=limit * _FETCH_FACTOR)
            return _compose(uid, items[:limit], mode="fallback_full", limit=limit)
        except Exception as e2:
            logger.debug("长期记忆注入跳过：%s", e2)
            return ""


def _pick_safety(items: List[dict], cap: int = 5) -> List[dict]:
    """安全底线：禁忌 + 健康声明全量注入（V2.1 不可被分层挤掉的部分）。"""
    out = [it for it in items
           if it.get("kind") in (_store.KIND_CONSTRAINT, _store.KIND_HEALTH)]
    out.sort(key=lambda it: _KIND_PRIORITY.get(it["kind"], 9))
    return out[:max(1, cap)]


def _pick_hot(items: List[dict], hot_max: int = 3,
              days: int = None, hits: int = None) -> List[dict]:
    """热层：近 N 天沉淀 / 命中次数 ≥ M（最近聊过的、常被用上的）。"""
    from datetime import datetime, timedelta
    try:
        days = int(getattr(settings, "MEMORY_HOT_DAYS", 3)) if days is None else days
        hits = int(getattr(settings, "MEMORY_HOT_HITS", 3)) if hits is None else hits
        cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    except Exception:
        return items[:hot_max]
    hot = [it for it in items
           if str(it.get("created_at") or "") >= cutoff
           or int(it.get("hit_count") or 0) >= hits]
    # 热层语义是"最近聊过的" → **新鲜度优先**（安全类已由 _pick_safety 兜住，
    # 目标类靠冷层块检索兜住）。早先按类型优先级排，结果刚说出口的
    # "最近开始戒酒" 被三条老目标挤掉 —— 用户刚说的反而看不见。
    hot.sort(key=lambda it: str(it.get("created_at") or ""), reverse=True)
    return hot[:max(1, hot_max)]


def _compose(uid, items: List[dict], *, mode: str, limit: int,
             hot: int = 0, cold_blocks: str = "") -> str:
    """拼装注入块 + 命中计数 + trace 留痕（唯一出口）。"""
    if not items:
        return ""
    lines = [f"- {KIND_LABELS.get(it['kind'], '记忆')}：{it['content']}"
             for it in items]
    block = ("【用户长期记忆】（历史对话沉淀，回答时优先遵守；"
             "与本次对话冲突时以本次为准）\n" + "\n".join(lines))
    _store.memory_store.mark_hit([it["id"] for it in items])
    try:
        from observability import add_trace_fields
        fields = {
            "memory_injected": len(items),
            "memory_injected_ids": ",".join(it["id"] for it in items[:8]),
            "memory_mode": mode,
        }
        if mode == "hot_cold":
            fields["memory_hot"] = hot
            fields["memory_cold_blocks"] = cold_blocks[:120]
        add_trace_fields(**fields)
    except Exception:
        logger.debug("记忆注入 trace 留痕失败（不影响注入）")
    return block
