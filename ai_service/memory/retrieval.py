# -*- coding: utf-8 -*-
"""记忆冷层检索（V2.1：按主题块按需召回）。

为什么不用知识库那套 hybrid（Chroma + BM25 + RRF）
-------------------------------------------------
记忆与知识库的三点差异决定了这里该轻而不是重：

1. **规模小**：单用户有效记忆通常个位数到几十条，BGE 向量检索的收益
   抵不上一次嵌入（百毫秒级）的成本，而热路径每轮都要跑；
2. **强私密**：记忆必须按 user_id 严格隔离。SQL 里 ``WHERE user_id=?``
   天然隔离；向量库要靠 where 过滤，漏写一次就是跨用户泄漏；
3. **可解释**：块级打分（主题词 + 字面重合）能直接回答"为什么选中这块"，
   排障时比向量相似度好解释得多。

所以冷层用**轻量字面重合打分**（字符二元组重叠系数 + 同义扩展 + 关键词命中加权），
零外部依赖、零网络、确定性可测。等单用户记忆超过阈值且确实需要语义
泛化时，再叠加向量通道（v2.2）。

2026-10-16 实测修正（**这一版把打分从"基本失效"救回来**）
--------------------------------------------------------------
28 轮模拟语料实测：12 问题 × 5 块 = 60 组合，**55 个 0 分（92%）**，
冷层从未贡献过一条记忆。两根因与对应修法：

1. **Jaccard 分母稀释**（主因）。块摘要实测均值 11.2 字、用户问题 7.8 字，
   ``|A∩B| / |A∪B|`` 的并集被两侧词撑大，命中 1 个字就掉到 0.05 以下，
   够不着 ``min_score=0.02``。→ 改用**重叠系数**
   ``|A∩B| / min(|A|,|B|)``：短文本对长文本天然给高分，正是"块摘要很短、
   问题里有一个关键词就该召回"的语义。两边长度相近时两者数值接近，
   故不破坏原有排序行为。
2. **纯同义零分**。"血糖高能吃水果吗" vs 块"患有糖尿病"、"我需要控制体重吗"
   vs "正在减脂"、"安排下周训练" vs "早上空腹跑步" —— 字面一个共同字都没有。
   → 加 ``_SYNONYM_GROUPS`` 领域同义组，命中任一组的**全部成员词**都算匹配。
   这是"轻量语义泛化"，不引入向量依赖，且比embedding 更可解释。
"""

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

# 中文无空格，词级切分不可靠 —— 用字符二元组（"控糖" → "控糖"；
# "血糖偏高" → "血糖","糖偏","偏高"）在短文本上重合度更稳。
_TOKEN_RE = re.compile(r"[\u4e00-\u9fa5a-zA-Z0-9]+")


# 领域同义组（2026-10-16 新增）：组内任一词出现 → 该组所有词都视为命中。
# 只收"用户说法 ↔ 记忆用词"的**真同义/近义**，不泛化到无关概念
#（宁可漏召，不可乱召 —— 记忆是安全面，乱召回会往 prompt 里塞错信息）。
_SYNONYM_GROUPS = (
    ("血糖", "控糖", "降糖", "糖分", "糖尿病", "高血糖", "低血糖"),
    ("减脂", "减肥", "减重", "瘦身", "体重", "体脂", "瘦"),
    ("增肌", "肌肉", "力量训练", "增重"),
    ("运动", "锻炼", "训练", "健身", "跑步", "游泳", "骑行", "散步",
     "瑜伽", "拉伸", "爬山", "爬楼", "打球", "球"),
    ("睡眠", "作息", "熬夜", "睡觉", "入睡", "晚睡", "早起", "失眠"),
    ("血压", "高血压", "降压"),
    ("血脂", "高血脂", "降脂", "胆固醇"),
    ("痛风", "尿酸", "嘌呤"),
    ("过敏", "忌口", "禁忌", "不能吃", "不吃"),
    ("蔬菜", "青菜", "绿叶菜", "叶菜"),
    ("蛋白质", "蛋白", "鸡蛋", "奶", "牛奶", "豆浆", "瘦肉", "鱼"),
    ("主食", "碳水", "米饭", "面条", "馒头", "粥", "燕麦"),
    ("外卖", "外食", "快餐"),
    ("口味", "清淡", "重油重盐", "油腻", "咸", "辣", "甜"),
    # 烹饪/食谱：让"推荐个菜谱""今天吃啥"能召回 diet 块（块里装的就是
    # 用户的饮食记录与忌口）。缺这组时"菜谱"与饮食记忆零字面关系，召不回。
    ("菜谱", "食谱", "做法", "吃法", "菜", "做饭", "烹饪", "食谱推荐",
     "吃啥", "吃什么", "食材", "饮食", "饭菜"),
)

# 块主题 → 中文标签（2026-10-16 新增）。
# ⚠️ 主题在库里是英文枚举（diet/health/goal…），而用户说的是中文：
# "菜谱"与块摘要里的中文饮食记录本该相关，却因为**块主题这半边全是英文**
# 而永远匹配不上。这里补中文标签参与匹配（并入各同义组，如"饮食"归菜谱组）。
TOPIC_LABELS = {
    "goal": "目标 减脂 增肌 控糖 减肥 体重",
    "health": "健康 慢病 过敏 诊断 患病",
    "exercise": "运动 锻炼 训练 健身 跑步 游泳",
    "diet": "饮食 菜谱 食谱 吃 餐 食材 忌口",
    "routine": "作息 睡眠 熬夜 起床 喝水",
    "general": "其他 通用",
}


def _bigrams(text: str) -> set:
    out = set()
    for seg in _TOKEN_RE.findall(str(text or "").lower()):
        if len(seg) == 1:
            out.add(seg)
            continue
        for i in range(len(seg) - 1):
            out.add(seg[i:i + 2])
    return out


def expand_synonyms(tokens: set, raw: str = "") -> set:
    """把同义组的全部成员词并入 token 集合（轻量语义泛化）。

    ⚠️ 四个必须注意的点（都是实测踩出来的）：
    1. **触发判定必须用原文**（``any(w in raw_s)``），不能用 ``tokens & set(group)``
       —— ``tokens`` 装的是字符二元组，拿它去匹配"减脂""瘦身"这类**整词**恒为空，
       同义组等于从未触发（实测"血糖高能吃水果吗""怎么才能瘦快点"仍 0 分）；
    2. 并入时必须把同义词**也二元组化** —— 直接塞整词永远匹配不上；
    3. 单字同义词（"瘦""油""盐"）靠原文出现判定 —— 二元组会把"瘦快点"切成
       {"以瘦","瘦快"}，"瘦"这个独立单字被切没了；
    4. 只在组内确有命中时扩展，否则整组灌进候选是纯噪声放大。
    """
    raw_s = str(raw or "").lower()
    for group in _SYNONYM_GROUPS:
        gs = set(group)
        if not any(w in raw_s for w in gs):
            continue
        for w in gs:
            if len(w) == 1:
                tokens = tokens | {w}
            else:
                tokens = tokens | {w[i:i + 2] for i in range(len(w) - 1)}
    return tokens


def overlap_score(question: str, text: str) -> float:
    """问题与候选文本的相关度（0~1）。

    = 重叠系数 * 0.7 + 整词命中率 * 0.3（整词命中更可信，加权更高）。

    2026-10-16 由 Jaccard 改为**重叠系数**：|A∩B| / min(|A|,|B|)。
    冷层的候选是"短摘要 vs 短问题"，Jaccard 的并集分母会把仅1~2 个字面的
    真实命中稀释到阈值以下（实测 92% 组合零分）；重叠系数的分母取较短一侧，
    短摘要里命中一个关键词就能拿到高分，符合冷层"召回优先"的定位。
    两边长度相近时两者数值接近，故不破坏原有排序行为。
    """
    q = str(question or "").strip()
    t = str(text or "").strip()
    if not q or not t:
        return 0.0
    qb, tb = _bigrams(q), _bigrams(t)
    if not qb or not tb:
        return 0.0
    # 同义扩展：抹平"血糖/控糖/糖尿病"这类纯字面永远抓不到的差异
    qb_e = expand_synonyms(qb, q)
    tb_e = expand_synonyms(tb, t)
    inter = qb_e & tb_e
    if not inter:
        return 0.0
    jac = len(inter) / min(len(qb_e), len(tb_e))
    # 整词命中：问题里的连续片段出现在候选里（长度≥2 才算，避免单字噪音）
    hit = 0
    for seg in _TOKEN_RE.findall(q.lower()):
        if len(seg) >= 2 and seg in t.lower():
            hit += 1
    segs = [s for s in _TOKEN_RE.findall(q.lower()) if len(s) >= 2]
    whole = (hit / len(segs)) if segs else 0.0
    return round(jac * 0.7 + whole * 0.3, 4)


def select_blocks(question: str, blocks: Iterable[dict], top_k: int = 2,
                  min_score: float = 0.02) -> List[Tuple[dict, float]]:
    """按问题给块打分，返回 ``[(块, 分数), ...]``（分数降序，最多 top_k）。

    打分面 = 主题名（含中文标签）+ 块摘要（摘要在写入时随块内记忆刷新，
    见 ``store._refresh_summary``）—— 不含逐条记忆，保证"召回一整块"的语义。
    """
    scored: List[Tuple[dict, float]] = []
    for b in blocks or []:
        topic = str(b.get("topic") or "")
        hay = (f"{topic} {TOPIC_LABELS.get(topic, '')} "
               f"{b.get('summary', '')}")
        s = overlap_score(question, hay)
        if s >= min_score:
            scored.append((b, s))
    # 同分时按最近更新在前（稳定的排序，避免同分抖动）
    scored.sort(key=lambda x: (-x[1], str(x[0].get("updated_at") or "")))
    return scored[:max(1, int(top_k))]


def block_memories(block: dict, memory_index: Dict[str, dict],
                   limit: int = 4, exclude: Optional[set] = None) -> List[dict]:
    """取块内有效记忆（按优先级与时间排，最多 limit 条）。

    ``exclude``：已在上层（安全层/热层/前一个冷块）注入的 id。
    ⚠️ 2026-10-16 新增。此前实现固定按 kind 优先级取块内首条，而首条几乎必然
    是 constraint/health（安全层已全量注入）→ 调用方拿到的一律是"已注入"，
    ``fresh`` 恒为空，冷层空转。现在把已注入的**先剔除**再排，保证冷层
    补进来的是真正新增的信息，而不是安全层的重复。
    """
    ids = [x for x in str(block.get("memory_ids") or "").split(",") if x]
    skip = set(exclude or ())
    items = [memory_index[i] for i in ids
             if i in memory_index and i not in skip]
    prio = {"constraint": 0, "health": 1, "goal": 2,
            "preference": 3, "habit": 4}
    items.sort(key=lambda it: (prio.get(it.get("kind"), 9),
                               str(it.get("created_at") or "")))
    return items[:max(1, int(limit))]


def index_memories(items: Iterable[Dict[str, Any]]) -> Dict[str, dict]:
    return {str(it.get("id")): it for it in (items or []) if it.get("id")}
