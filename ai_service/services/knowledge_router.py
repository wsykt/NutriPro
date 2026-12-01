"""知识路由层 KnowledgeRouter（五库物理隔离后的统一检索入口）

职责：
1. 查询意图识别：关键词规则 → 目标物理集合组合
2. 域独立检索参数：各集合独立 top_k（权威指南多取、食物成分少取）
3. 多库并行检索：按意图映射同时检索多个集合，跨库合并
4. 库内多标签并行：人群 + 类别标签 $in 过滤
5. 集合级 ACL：不同 Agent 仅能访问授权集合（p8）

不依赖 LLM（纯规则），保证离线/低延迟场景可用。
"""

import re
from typing import Any, Dict, List, Optional

from runtime.deadline import deadline_expired
from services import retrieval_contract as rc
from services.knowledge_policy import filter_hits
from utils.log_config import get_logger
from vector.retriever import retriever

_logger = get_logger("knowledge_router")

# ============================================================
# 轻量重排（无模型的确定性精排）
# ============================================================
# 背景（2026-10-17 实测）：``RERANKER_MODEL_PATH``（bge-reranker-base）目录不存在，
# 交叉编码精排一直在**静默降级**，于是合并后的顺序只靠 RRF 融合分 ——
# 「高血压能吃咸菜吗」的第 2 条是「剩菜」（字面相近、语义无关），
# 「痛风能不能吃海鲜」的正确答案排到第 4，前 3 条全是噪声。
#
# 这里补一层**不依赖模型**的精排：中文二元组覆盖率。
# 它治不了同义词（"血糖高" vs "糖尿病"），但能干净地压掉字面噪声：
# 「咸菜」与「剩菜」的二元组零重叠，而「高血压…咸菜」覆盖 3/7。
#
# 权重可调（``KB_LEXICAL_RERANK_WEIGHT``，0 = 关闭）。默认值由
# ``scripts/eval_retrieval.py`` 扫参得出，不是拍脑袋。
_PUNCT_RE = re.compile(r"[\s，。！？、；：（）()\[\]「」《》\-—·,.!?;:\"']+")


def _bigrams(text: str) -> set:
    s = _PUNCT_RE.sub("", str(text or ""))
    if len(s) < 2:
        return set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def lexical_cover(query: str, doc: str) -> float:
    """查询二元组被文档覆盖的比例（0~1）。"""
    q = _bigrams(query)
    if not q:
        return 0.0
    return len(q & _bigrams(doc)) / len(q)


# ============================================================
# 域独立检索参数（各集合独立 top_k）
# ============================================================
KB_TOP_K: Dict[str, int] = {
    "kb_guide": 5,       # 权威指南：多取几条精确答案
    # 食物成分：候选要多给。域 top_k 是在"默认形态优先"重排**之前**截断的，
    # 而 hybrid 的 BM25 融合容易把带修饰的长名（"鸡蛋（藏鸡蛋）"）顶到前面，
    # 只给 3 条会把"鸡蛋"这张默认卡直接挤掉（2026-10-18 实测）。
    # 最终交给 LLM 的仍是 top_k 条，这里多取只是给重排留余地。
    "kb_food": 6,
    "kb_crowd": 4,       # 人群建议
    "kb_literature": 4,  # 文献
    "kb_templates": 4,   # AI 模板
}

ALL_COLLECTIONS = list(KB_TOP_K.keys())

# ============================================================
# 查询意图 → 目标集合映射（多库并行）
# ============================================================
INTENT_COLLECTIONS: Dict[str, List[str]] = {
    # 指南/原则类查询：指南 + 人群 + 文献
    "guide": ["kb_guide", "kb_crowd", "kb_literature"],
    # 食物/营养类查询：食物库 + 文献
    "food": ["kb_food", "kb_literature"],
    # 人群定制类查询（如"糖尿病怎么吃"）：人群 + 指南 + 食物（多库并行）
    "crowd": ["kb_crowd", "kb_guide", "kb_food"],
    # 学术/文献类查询：文献 + 指南
    "literature": ["kb_literature", "kb_guide"],
    # 模板命中类（四功能标准化输出）：模板库为主
    "template": ["kb_templates", "kb_crowd"],
    # 默认全库
    "general": ["kb_guide", "kb_crowd", "kb_literature", "kb_food"],
}

# ============================================================
# 集合级 ACL（Agent → 授权集合），p8
# ============================================================
AGENT_ALLOWED_COLLECTIONS: Dict[str, List[str]] = {
    # 健康问答：全知识域（但模板不作为权威来源）
    "qa": ["kb_guide", "kb_crowd", "kb_literature", "kb_food"],
    # 一日饮食方案：模板 + 食物 + 人群
    "diet_plan": ["kb_templates", "kb_food", "kb_crowd", "kb_guide"],
    # 食材菜谱推荐：模板 + 食物 + 人群
    "food_recommend": ["kb_templates", "kb_food", "kb_crowd", "kb_guide"],
    # 个性化运动方案：人群 + 指南（运动医学类权威内容在指南/文献库）
    "exercise": ["kb_crowd", "kb_guide", "kb_literature"],
    # 科普文章生成：文献 + 指南 + 人群
    "article": ["kb_literature", "kb_guide", "kb_crowd"],
}

# ============================================================
# 人群关键词表（意图识别 + 库内标签过滤）
# ============================================================
CROWD_KEYWORDS: Dict[str, List[str]] = {
    "糖尿病患者": ["糖尿病", "血糖", "糖友", "高血糖", "降糖", "胰岛", "低血糖"],
    "孕妇": ["孕妇", "孕期", "怀孕", "妊娠", "孕中", "孕晚", "孕早期", "哺乳", "产妇", "叶酸", "胎儿"],
    "老年人": ["老人", "老年", "中老年", "长辈", "骨质疏松", "肌少症"],
    "青少年": ["青少年", "学生", "儿童", "少年", "初中", "高中", "成长期"],
    "健身人群": ["健身", "增肌", "减脂", "肌肉", "蛋白粉", "塑形", "力量训练", "有氧"],
    "高血压": ["高血压", "血压", "降压", "收缩压", "舒张压"],
    "心血管": ["心血管", "心脏", "冠心病", "血脂", "胆固醇", "动脉粥样", "甘油三酯"],
}

# ============================================================
# 意图关键词
# ============================================================
FOOD_INTENT_WORDS = [
    "食物", "食材", "吃", "食补", "热量", "卡路里", "蛋白质", "碳水", "脂肪", "膳食纤维",
    "GI", "钙", "铁", "叶酸", "DHA", "维生素", "含量", "营养素", "补铁", "补钙", "补蛋白",
    "水果", "蔬菜", "肉类", "主食", "奶", "豆",
]
GUIDE_INTENT_WORDS = [
    "指南", "准则", "原则", "标准", "建议", "核心推荐", "膳食宝塔", "营养标准", "餐次",
]
LITERATURE_INTENT_WORDS = [
    "研究", "文献", "论文", "临床", "试验", "Meta", "荟萃", "循证", "统计", "队列",
    "综述", "RCT", "随机对照", "系统评价", "PMID",
]
TEMPLATE_INTENT_WORDS = [
    "饮食方案", "一日三餐", "食谱", "菜谱", "运动方案", "训练计划", "一周", "健身计划",
]

# ============================================================
# 三级检索粒度识别（document / paragraph / fact）
# ============================================================
DOC_LEVEL_WORDS = {
    # 整篇/全文：指南全文、整篇文献、完整方案
    "document": ["全文", "整篇", "完整指南", "完整版", "整份", "全篇", "原文", "原文档", "整篇文章"],
    # 段落/片段：某一段落、具体条文
    "paragraph": ["段落", "某段", "片段", "条文", "条款", "小节", "章节"],
    # 事实/单条：某个数据、单条卡片、具体数值
    "fact": ["数据", "数值", "单条", "卡片", "具体含量", "某个事实", "条目"],
}


def detect_doc_level(query: str) -> Optional[str]:
    """识别查询期望的检索粒度（无显式词 → None 不限粒度）"""
    for level, words in DOC_LEVEL_WORDS.items():
        for w in words:
            if w in query:
                return level
    return None


def detect_crowd(query: str) -> Optional[str]:
    """识别查询中的人群标签（库内标签过滤用）"""
    for crowd, words in CROWD_KEYWORDS.items():
        for w in words:
            if w in query:
                return crowd
    return None


def detect_intent(query: str) -> str:
    """规则意图识别（按优先级：食物 > 人群 > 指南 > 文献 > 模板）"""
    # 人群定制优先（如"糖尿病怎么吃" → crowd 意图，多库并行人群+食物）
    crowd = detect_crowd(query)
    if crowd and any(w in query for w in FOOD_INTENT_WORDS):
        return "crowd"
    if crowd:
        return "crowd"
    if any(w in query for w in FOOD_INTENT_WORDS):
        return "food"
    if any(w in query for w in GUIDE_INTENT_WORDS):
        return "guide"
    if any(w in query for w in LITERATURE_INTENT_WORDS):
        return "literature"
    if any(w in query for w in TEMPLATE_INTENT_WORDS):
        return "template"
    return "general"


_CARD_NAME_RE = re.compile(r'^(.*?)（[^）]{2,40}）：')
_MODIFIER_RE = re.compile(r'[（(][^)）]*[)）]')


def _card_name(hit: Dict) -> str:
    """从食物卡正文提取名称部分（「名称（类别）：每100克…」→ 名称）。"""
    text = hit.get("content") or hit.get("document") or ""
    m = _CARD_NAME_RE.match(text)
    return m.group(1) if m else text[:20]


def _prefer_default_form(pool: List[Dict]) -> None:
    """同**基础名**的食物卡里，把名称最短的（默认形态）排到最前。

    为什么需要：精排按语义相似度打分，带修饰的长名字面重合更多反而排更前
    （2026-10-18 实测：问"鸡蛋热量"，top1 是「鸡蛋（乌鸡蛋，绿皮）170」，
    而「鸡蛋 139」排第 4 之后）。

    ⚠️ 必须按基础名**分组**后只在组内调整。早期版本把所有 default 卡无差别
    提前，结果"鸡蛋粉 545kcal"被顶到"乌鸡蛋"前面——比原来更糟。
    组间仍按原分数顺序，所以不会把不相关的结果提上来。
    """
    if not pool:
        return
    food = [h for h in pool if h.get("_collection") == "kb_food"]
    if len(food) < 2:
        return
    rest = [h for h in pool if h.get("_collection") != "kb_food"]

    groups: Dict[str, List[Dict]] = {}
    for h in food:
        base = _MODIFIER_RE.sub("", _card_name(h))      # 去掉括号修饰 → 基础名
        groups.setdefault(base or "?", []).append(h)

    def _best_score(items: List[Dict]) -> float:
        return max((float(i.get("rerank_score") or i.get("score") or 0)
                    for i in items), default=0.0)

    ranked: List[Dict] = []
    for base in sorted(groups, key=lambda b: -_best_score(groups[b])):
        # 组内：名称越短越可能是默认形态（"鸡蛋" < "鸡蛋（乌鸡蛋，绿皮）"）
        ranked.extend(sorted(groups[base],
                              key=lambda h: len(_card_name(h))))

    pool[:] = ranked + rest


def _lexical_weight() -> float:
    """轻量重排权重：**只在交叉编码模型不可用时生效**。

    优先用 bge-reranker（hit@1 实测 100%）；模型缺失时退到词覆盖重排
    （压得住"咸菜 vs 剩菜"这类字面噪声，但压不住同义改写）。
    ``KB_LEXICAL_RERANK_WEIGHT=0`` 可强制关闭兜底。
    """
    try:
        from config.settings import settings
        base = float(getattr(settings, "KB_LEXICAL_RERANK_WEIGHT", 0.35) or 0)
    except Exception:
        base = 0.35
    if base <= 0:
        return 0.0
    try:
        from vector.reranker import reranker
        if getattr(reranker, "available", False):
            return 0.0   # 模型可用 → 让位给交叉编码
    except Exception:
        pass
    return base


def _lexical_rerank(query: str, pool: List[Dict], weight: float) -> None:
    """就地重排候选池：``(1-w)*归一化RRF + w*词覆盖``。

    归一化用池内 min-max（各集合分数口径不同，绝对值不可比）。
    """
    scores = []
    for h in pool:
        sim = h.get("similarity")
        s = float(sim) if isinstance(sim, (int, float)) else float(h.get("score") or 0)
        scores.append(s)
    lo, hi = (min(scores), max(scores)) if scores else (0.0, 0.0)
    span = (hi - lo) or 1.0
    for h, s in zip(pool, scores):
        rrf = (s - lo) / span
        doc = h.get("document") or h.get("content") or ""
        h["_lexical"] = round(lexical_cover(query, doc), 4)
        h["_blend"] = round((1 - weight) * rrf + weight * h["_lexical"], 4)
    pool.sort(key=lambda x: -float(x.get("_blend") or 0))


class KnowledgeRouter:
    """五库路由 + 并行检索调度"""

    def __init__(self):
        self.collections = ALL_COLLECTIONS
        self.top_k_config = KB_TOP_K
        self.intent_map = INTENT_COLLECTIONS
        self.acl = AGENT_ALLOWED_COLLECTIONS

    # ---------- 路由解析 ----------

    def route(self, query: str, agent: Optional[str] = None) -> Dict:
        """解析查询 → {intent, crowd, collections, top_k, doc_level}"""
        intent = detect_intent(query)
        crowd = detect_crowd(query)
        doc_level = detect_doc_level(query)
        base_cols = self.intent_map.get(intent, self.intent_map["general"])

        # ACL：Agent 授权集合 ∩ 意图集合（未指定 agent → 全量）
        if agent and agent in self.acl:
            allowed = set(self.acl[agent])
            collections = [c for c in base_cols if c in allowed]
            if not collections:
                collections = [c for c in self.acl[agent]]  # 兜底：Agent 全部授权集合
        else:
            collections = base_cols

        top_k = {c: self.top_k_config.get(c, 4) for c in collections}
        return {
            "intent": intent,
            "crowd": crowd,
            "collections": collections,
            "top_k": top_k,
            "doc_level": doc_level,
        }

    # ---------- 并行多库检索 ----------

    def parallel_retrieve(self, query: str, top_k: int = 5,
                          target_crowd: Optional[str] = None,
                          agent: Optional[str] = None,
                          use_hybrid: bool = True,
                          doc_level: Optional[str] = None,
                          usage: Optional[str] = None,
                          diagnostics: Optional[Dict[str, Any]] = None) -> List[Dict]:
        """多库并行检索（核心入口）

        按意图路由到多个集合，每集合按域独立 top_k 检索后合并；
        支持库内多标签并行（人群 + 类别 $in 过滤）；
        支持三级检索粒度（document/paragraph/fact）。
        usage：来源用途授权；None 时仅执行撤回过滤并标注等级。
        diagnostics：可选诊断字典；会写入 ``status/status_message/degraded``，
        区分"没有相关知识"与"检索失败/未路由"。
        """
        diag: Dict[str, Any] = diagnostics if diagnostics is not None else {}
        diag.setdefault("collections", {})
        diag.setdefault("collection_errors", [])

        route_info = self.route(query, agent=agent)
        collections = route_info["collections"]
        crowd = target_crowd or route_info["crowd"]
        level = doc_level or route_info["doc_level"]

        _logger.info(
            f"[路由] intent={route_info['intent']} crowd={crowd} "
            f"doc_level={level} collections={collections} top_k={route_info['top_k']}"
        )

        if not collections:
            diag["status"] = rc.STATUS_NOT_ROUTED
            diag["status_message"] = rc.status_message(rc.STATUS_NOT_ROUTED)
            diag["degraded"] = True
            return []

        merged = []
        attempted = 0
        failed = 0
        upstream_statuses: List[str] = []
        deadline_hit = False
        # 单库（或指定子集）按域 top_k 检索
        for idx, col_name in enumerate(collections):
            # STAGE_DEADLINE_RETRIEVAL 的生效范围（2026-11-14 明确）：
            # 只决定「还要不要发起下一个检索源」。已经开始的那次 Chroma/embedding
            # 调用是同步库调用，没有可中断参数，不在这里硬切。
            if deadline_expired():
                deadline_hit = True
                _logger.warning(
                    "[deadline] 检索阶段预算已耗尽，跳过剩余 %d 个集合：%s",
                    len(collections) - idx, collections[idx:])
                break
            per_k = route_info["top_k"].get(col_name, 4)
            per_k = max(per_k, top_k // max(1, len(collections)))  # 保证总结果量 ≥ top_k
            try:
                # 用途/状态/撤回统一在本层出口过滤（见下方 filter_hits），
                # 这样 BM25-only、向量融合等所有路径都走同一道门。
                if use_hybrid:
                    hits = retriever.hybrid_retrieve(
                        query,
                        top_k=per_k, target_crowd=crowd,
                        collections=[col_name], doc_level=level,
                        use_rerank=False,  # 各库先不做交叉编码精排，合并后统一精排一次（省 CPU）
                    )
                else:
                    hits = retriever.search(
                        query,
                        top_k=per_k, target_crowd=crowd,
                        collections=[col_name], doc_level=level,
                    )
                attempted += 1
                upstream_statuses.append(rc.STATUS_OK if hits else rc.STATUS_NO_MATCHES)
                diag["collections"][col_name] = {
                    "status": rc.STATUS_OK if hits else rc.STATUS_NO_MATCHES,
                    "hits": len(hits or []),
                }
                for h in hits or []:
                    h["_collection"] = col_name
                merged.extend(hits or [])
            except Exception as e:
                failed += 1
                info = rc.classify_exception(e)
                upstream_statuses.append(info["status"])
                diag["collection_errors"].append({"collection": col_name, **info})
                diag["collections"][col_name] = {
                    "status": info["status"],
                    "error": info["error"],
                }
                _logger.warning(f"并行检索失败 [{col_name}]: {e}")

        raw_hits = len(merged)
        merged, governance = filter_hits(merged, usage=usage)
        diag["router_governance"] = governance

        # 跨库合并：先按相关性排序，再保各库代表性（避免单库垄断）。
        # ⚠️ hybrid 路径（rrf_fuse 融合结果）只有 score（RRF 融合分），没有
        # similarity —— 只读 similarity 会全按 0 排序（静默失效），
        # 候选池将按集合遍历顺序截断，排在后面的库整体被砍掉。
        def _rank_key(h: Dict) -> float:
            sim = h.get("similarity")
            if isinstance(sim, (int, float)):
                base = float(sim)
            else:
                sc = h.get("score")
                base = float(sc) if isinstance(sc, (int, float)) else 0.0
            # 默认形态加权：hybrid 的 BM25 会让"鸡蛋"出现次数更多的长名卡
            # （"鸡蛋（藏鸡蛋）"3 次 vs "鸡蛋"2 次）TF 更高，从而把默认形态挤出候选。
            # 这里按名称长度给短名加分（名称越短越可能是用户说的那个默认形态）。
            if h.get("_collection") == "kb_food":
                base += max(0.0, 0.5 - len(_card_name(h)) * 0.05)
            return base

        merged.sort(key=lambda x: -_rank_key(x))
        # 统一精排：只对合并后头部候选池做一次交叉编码（避免每库重复 CPU 推理）。
        # 候选池上限 top_k×2：长 prompt 下单对交叉编码可达数百 token，必须严格控制规模。
        pool = merged[: top_k * 2]
        if len(pool) > 1 and use_hybrid:
            try:
                from vector.reranker import reranker
                pool = reranker.rerank(query, pool, top_k=top_k * 2, usage=usage)
            except Exception as e:
                _logger.warning(f"统一精排失败，降级为融合排序: {e}")
        # 轻量重排只在**交叉编码模型缺失**时启用（兜底，见 _lexical_weight）。
        # 模型就位后它必须让位：实测模型版 hit@1 100%，词覆盖版只到 75%~（同级噪声压不住）。
        weight = _lexical_weight()
        if weight > 0 and pool:
            _lexical_rerank(query, pool, weight)

        # 默认形态优先：用户问"菠菜"要答鲜菠菜 28kcal，不是"菠菜（脱水）"308kcal。
        # 精排按语义相似度打分，带修饰的长名往往字面重合更多而排更前
        # （2026-10-18 实测：鸡蛋的 top1 曾是"乌鸡蛋 170"而非"鸡蛋 139"）。
        _prefer_default_form(pool)

        # 简单交叉合并：轮询各集合取最相关，保证多库都有结果
        final = self._round_robin_merge(pool, top_k)

        if failed >= len(collections):
            status = (
                rc.STATUS_UNAVAILABLE
                if upstream_statuses
                and all(s == rc.STATUS_UNAVAILABLE for s in upstream_statuses)
                else rc.STATUS_FAILED
            )
        elif deadline_hit:
            status = rc.STATUS_PARTIAL_FAILURE
        else:
            status = rc.decide_status(
                raw_hits=raw_hits,
                kept_hits=len(final),
                attempted_collections=attempted,
                failed_collections=failed,
            )
        diag["status"] = status
        diag["status_message"] = rc.status_message(status)
        diag["degraded"] = rc.is_degraded(status)
        diag["raw_hits"] = raw_hits
        diag["kept_hits"] = len(final)
        diag["route"] = {
            "intent": route_info["intent"],
            "crowd": crowd,
            "doc_level": level,
            "collections": list(collections),
        }
        return final

    @staticmethod
    def _round_robin_merge(merged: List[Dict], top_k: int) -> List[Dict]:
        """轮询合并：按集合轮流取当前最相关结果，保证多库覆盖

        语义：top_k 是结果上限而非目标量——候选总数不足 top_k 时有多少取多少。
        防御性：每轮记录是否产生进展（追加结果或清空集合），候选耗尽仍无进展时
        立即退出，杜绝死循环（候选被 used_ids 标记但未从 items 删除的场景）。
        """
        by_col: Dict[str, List[Dict]] = {}
        for h in merged:
            by_col.setdefault(h.get("_collection", ""), []).append(h)
        final = []
        used_ids = set()
        while len(final) < top_k and by_col:
            progressed = False
            for col, items in list(by_col.items()):
                if len(final) >= top_k:
                    break
                if not items:
                    by_col.pop(col, None)
                    progressed = True
                    continue
                # 取该库当前最相关且未使用的结果
                candidate = None
                for it in items:
                    if id(it) not in used_ids:
                        candidate = it
                        break
                if candidate:
                    final.append(candidate)
                    used_ids.add(id(candidate))
                    progressed = True
            if not progressed:
                # 候选已全部耗尽（items 仍有残留但无未用结果）→ 防止死循环
                break
        return final[:top_k]


# 全局单例
knowledge_router = KnowledgeRouter()
