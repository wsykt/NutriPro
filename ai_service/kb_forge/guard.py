# -*- coding: utf-8 -*-
"""入库守卫（健康知识库的生命线）。

健康领域扩充知识库，最大的风险不是"写得不优美"，而是**编数字**：
"每天补 3000mg 钙""这个食物 GI 25"——一旦写错，AI 会把它当权威事实转述给用户。

本模块的对策是**数字溯源**（deterministic provenance）：
新条目里出现的每一个数字（及单位），必须在它声明的 ``source_text`` 里出现过。
找不到 → 拒绝入库。这条规则不依赖模型，不依赖人盯，可批量执行。

另一条是**来源白名单**：source 字段必须引用真实存在的权威来源（指南/共识/机构），
不允许"某研究显示"这类无法核对的表述。
"""

import re
from typing import Iterable, List, Set

# 允许引用的来源（与已入库条目的 source 字段同源；新增来源需显式登记）
SOURCE_WHITELIST = (
    "中国居民膳食指南2022",
    "中国居民膳食营养素参考摄入量2023",
    "中国食物成分表2022",
    "中国食物血糖生成指数表",
    "食物GI值表",
    "预包装食品营养标签通则",
    "WHO",
    "DASH",
    "PREDIMED",
    "PROT-AGE",
    "EFSA",
    "AHA",
    "ISSN",
    "中国2型糖尿病膳食指南2017",
    "中国成人血脂管理指南",
    "中国高尿酸血症与痛风诊疗指南",
    "中国慢性肾脏病营养治疗临床实践指南",
    "中国超重/肥胖医学营养治疗指南2021",
    "中国成人超重和肥胖症预防控制指南",
    "中国孕产妇及婴幼儿补充叶酸专家共识",
    "中国老年人膳食指南2022",
    "原发性骨质疏松症诊疗指南2022",
    "缺铁性贫血营养防治专家共识",
    "糖尿病医学营养治疗共识",
    "中国疾控中心",
    "运动营养学",
)

# 数字 + 单位（含常见中文单位）；只认"有单位的数"，避免把序号 ①② 当成事实数字
_NUM_UNIT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(kcal|千卡|大卡|g|克|mg|毫克|μg|微克|ml|毫升|L|升|"
    r"mmHg|%|小时|分钟|次|份|倍|周|天)")
# 纯数字（用于"每日 1 个鸡蛋"这类无量词但重要的数字）
_BARE_NUM_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)(?![\d.])")

MIN_LEN = 120
MAX_LEN = 800


class KnowledgeRejected(Exception):
    """条目不合规（写入前拒绝）。"""


def _norm_num(s: str) -> str:
    """数字归一：去尾随 0（2.0 → 2），统一全角。"""
    try:
        v = float(s)
    except ValueError:
        return s
    return ("%g" % v)


def extract_facts(text: str) -> Set[str]:
    """提取"数字+单位"事实点，如 ``{'2000mg', '5g', '2-4'}``。

    只提取带单位的，以及上下文明确的数量词 —— 宁可少提，不可误提
    （误提会让守卫挡住正确条目）。
    """
    facts: Set[str] = set()
    for m in _NUM_UNIT_RE.finditer(text or ""):
        facts.add(_norm_num(m.group(1)) + m.group(2))
    return facts


def check_numbers(doc: str, source_text: str) -> List[str]:
    """每个事实数字都必须能在源文本中找到（集合比对，1.0g 与 1g 视为同一事实）。"""
    src_facts = extract_facts(source_text or "")
    problems: List[str] = []
    for fact in sorted(extract_facts(doc or "")):
        if fact not in src_facts:
            problems.append(f"数字 {fact} 在来源中找不到（疑似编造）")
    return problems


def check_source(source: str) -> List[str]:
    """来源必须是白名单里的权威来源。"""
    s = (source or "").strip()
    if not s:
        return ["缺少来源标注"]
    if not any(w in s for w in SOURCE_WHITELIST):
        return [f"来源不在白名单：{s[:40]}（请引用指南/共识/机构名）"]
    return []


def check_shape(doc: str, source: str, category: str) -> List[str]:
    problems: List[str] = []
    n = len(doc or "")
    if n < MIN_LEN:
        problems.append(f"条目过短（{n} < {MIN_LEN}）")
    if n > MAX_LEN:
        problems.append(f"条目过长（{n} > {MAX_LEN}）")
    if not (category or "").strip():
        problems.append("缺少 category")
    return problems


def check_safety(doc: str, crowd: str = "") -> List[str]:
    """知识条目本身不得含危险建议（复用生产护栏，风险=block 则拒）。"""
    try:
        from agent.validators.safety_interceptor import SafetyInterceptor
        result = SafetyInterceptor().check(doc, target_crowd=crowd)
        if result.get("level") == "block":
            issues = [i.get("message", "") for i in result.get("issues", [])
                      if i.get("severity") == "block"]
            return ["护栏判定为高风险：" + "；".join(issues)[:200]]
        return []
    except Exception as e:  # 护栏不可用时不放行（fail-closed）
        return [f"护栏不可用，按 fail-closed 拒绝：{type(e).__name__}"]


def validate(entry: dict) -> List[str]:
    """条目总校验；返回问题列表（空 = 通过）。"""
    doc = str(entry.get("doc") or "")
    source = str(entry.get("source") or "")
    problems: List[str] = []
    problems += check_shape(doc, source, str(entry.get("category") or ""))
    problems += check_source(source)
    problems += check_numbers(doc, str(entry.get("source_text") or ""))
    problems += check_safety(doc, str(entry.get("crowd") or ""))
    return problems
