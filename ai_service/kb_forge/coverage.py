# -*- coding: utf-8 -*-
"""知识库覆盖分析（扩充的第一步：先知道缺什么）。

方法：**关键词命中矩阵**，不依赖 LLM、可复现。
- 主题轴：每个主题一组关键词，统计命中该主题的 chunk 数；
- 人群轴：统计 metadata.crowd 与文本里的人群说法；
- 输出：``(主题, 命中数)`` 与 ``(人群, 命中数)``，按命中数升序 → 缺口在前。

为什么不用 embedding 聚类做这件事：聚类的簇不可命名，无法回答"我缺哪个主题"。
关键词表可以随业务评审一起走，可 diff、可审计 —— 与 TOPIC_TERMS 的做法一致。

只统计**真知识集合**（kb_guide / kb_crowd / kb_literature / kb_food）。
``kb_templates`` 是系统生成的回答模板（1425 条，占全库 94%），
它不是知识，把它算进覆盖会得出"知识很丰富"的假象。
"""

from typing import Dict, Iterable, List, Tuple

# 真知识集合（qa / diet_plan / exercise 的实际检索来源）
KNOWLEDGE_COLLECTIONS = ("kb_guide", "kb_crowd", "kb_literature", "kb_food")

# 主题词表：覆盖一个健康助手最常被问到的方向
TOPIC_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "控盐/钠": ("钠", "食盐", "盐", "血压"),
    "控糖/添加糖": ("添加糖", "游离糖", "含糖饮料", "糖摄入"),
    "控油/脂肪质量": ("饱和脂肪", "反式脂肪", "烹调油", "脂肪"),
    "蛋白质": ("蛋白质", "优质蛋白", "氨基酸"),
    "膳食纤维": ("膳食纤维", "纤维", "全谷物"),
    "钙与骨骼": ("钙", "骨质疏松", "骨密度"),
    "铁与贫血": ("铁", "贫血", "血红素"),
    "维生素D": ("维生素D", "维D", "日照"),
    "饮水": ("饮水", "喝水", "水分", "ml"),
    "体重管理": ("体重", "减重", "肥胖", "热量缺口"),
    "血糖管理": ("血糖", "GI", "升糖", "胰岛素"),
    "血脂管理": ("血脂", "胆固醇", "LDL", "甘油三酯"),
    "尿酸/痛风": ("尿酸", "痛风", "嘌呤"),
    "肾功能": ("肾", "蛋白尿", "CKD"),
    "肠道健康": ("肠道", "便秘", "益生菌", "膳食纤维"),
    "睡眠与代谢": ("睡眠", "熬夜", "作息"),
    "运动营养": ("运动", "抗阻", "有氧", "训练"),
    "外食/外卖": ("外食", "外卖", "餐馆", "聚餐"),
    "早餐": ("早餐",),
    "加餐/零食": ("加餐", "零食", "坚果"),
    "烹调方式": ("烹调", "清蒸", "油炸", "烹饪"),
    "食品安全": ("食品安全", "生熟", "变质", "隔夜"),
    "营养补剂": ("补剂", "维生素片", "蛋白粉", "保健品"),
    "素食": ("素食", "纯素", "植物蛋白"),
    "酒精": ("酒精", "饮酒", "喝酒"),
    "咖啡因": ("咖啡因", "咖啡", "茶"),
    "孕期营养": ("孕期", "妊娠", "叶酸", "哺乳"),
    "儿童青少年": ("儿童", "青少年", "生长发育"),
    "老年营养": ("老年", "肌少", "咀嚼", "吞咽"),
    "增肌减脂": ("增肌", "减脂", "体脂"),
    "慢病共病": ("共病", "合并", "共存", "多种慢病", "并发症", "多病"),
    "用药与营养": ("药物", "相互作用", "服药"),
}

# 人群词表（与 canonical 短名 + 常见长名对齐）
CROWD_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "普通人": ("普通", "成人", "一般人群"),
    "健身": ("健身", "增肌", "运动人群"),
    "老年": ("老年", "老人", "长者", "肌少"),
    "孕妇": ("孕", "妊娠", "哺乳", "叶酸"),
    "青少年": ("青少年", "儿童", "学生", "生长"),
    "糖尿病": ("糖尿病", "血糖", "胰岛素"),
    "高血压": ("高血压", "血压", "DASH"),
    "高血脂": ("血脂", "胆固醇", "甘油三酯"),
    "痛风": ("痛风", "尿酸", "嘌呤"),
    "肾病": ("肾", "CKD", "蛋白尿"),
}


def _hit(text: str, keywords: Iterable[str]) -> bool:
    t = text or ""
    return any(k in t for k in keywords)


def analyze(docs: List[str], crowds: List[str] = ()) -> Dict[str, List[Tuple[str, int]]]:
    """统计两张覆盖表（按命中数升序，缺口在前）。

    ``crowds`` 为每条 doc 对应的 crowd metadata（可空）。
    """
    topics: List[Tuple[str, int]] = []
    for topic, kws in TOPIC_KEYWORDS.items():
        n = sum(1 for d in docs if _hit(d, kws))
        topics.append((topic, n))
    topics.sort(key=lambda x: (x[1], x[0]))

    crowd_table: List[Tuple[str, int]] = []
    for crowd, kws in CROWD_KEYWORDS.items():
        n_text = sum(1 for d in docs if _hit(d, kws))
        n_meta = sum(1 for c in crowds if c and _hit(c, kws))
        crowd_table.append((crowd, max(n_text, n_meta)))
    crowd_table.sort(key=lambda x: (x[1], x[0]))

    return {"topics": topics, "crowds": crowd_table}


def load_corpus(client) -> Tuple[List[str], List[str], Dict[str, int]]:
    """从 Chroma 读真知识集合，返回 ``(docs, crowds, 每集合计数)``。"""
    docs: List[str] = []
    crowds: List[str] = []
    counts: Dict[str, int] = {}
    for name in KNOWLEDGE_COLLECTIONS:
        try:
            col = client.get_collection(name)
        except Exception:
            counts[name] = 0
            continue
        got = col.get(include=["documents", "metadatas"])
        d = got.get("documents") or []
        m = got.get("metadatas") or []
        counts[name] = len(d)
        docs.extend(d)
        crowds.extend([str((x or {}).get("crowd") or "") for x in m])
    return docs, crowds, counts


def format_report(result: Dict[str, List[Tuple[str, int]]],
                  counts: Dict[str, int]) -> str:
    """人类可读报告（缺口在前，标注空档/薄弱/达标）。"""
    total = sum(counts.values())
    lines = ["知识库覆盖报告", "=" * 46,
             f"真知识 chunk 总数：{total}",
             "  集合分布：" + "，".join(f"{k}={v}" for k, v in counts.items()),
             "",
             "【主题覆盖】（命中数升序，0 = 完全空白）"]
    for topic, n in result["topics"]:
        mark = "□ 空白" if n == 0 else ("△ 薄弱" if n <= 2 else "· 达标")
        lines.append(f"  {mark}  {topic:<12} {n}")
    lines.append("")
    lines.append("【人群覆盖】")
    for crowd, n in result["crowds"]:
        mark = "□ 空白" if n == 0 else ("△ 薄弱" if n <= 2 else "· 达标")
        lines.append(f"  {mark}  {crowd:<8} {n}")

    blanks = [t for t, n in result["topics"] if n == 0]
    weak = [t for t, n in result["topics"] if 0 < n <= 2]
    lines.append("")
    lines.append(f"结论：主题空白 {len(blanks)} 项、薄弱 {len(weak)} 项")
    if blanks:
        lines.append("  建议优先补：" + "、".join(blanks[:8]))
    return "\n".join(lines)
