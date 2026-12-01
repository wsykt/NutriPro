# -*- coding: utf-8 -*-
"""食物**权威参照集**的加载与匹配（用于覆盖线上库的脏数值）。

两个来源，按优先级：
  1. ``data/cfcd_reference.json`` —— 《中国食物成分表标准版（第6版）》，
     1493 条原始 → 1279 个可查名（主名+别名）。国标，最权威。
  2. ``data/food_reference.json`` —— health-main 项目里清洗过的 153 条精简库。
     CFCD 覆盖不到的由它兜底。

生成方式见 ``scripts/fetch_cfcd.py`` + ``scripts/build_cfcd_reference.py``、
``scripts/export_food_reference.py``。

匹配的三级（**越靠后越保守**）
--------------------------------------------------------------------------
1. ``exact``  完整名直接命中（651 条）—— 最可信
2. ``strip``  去掉**非形态**括号后命中（85 条）—— "鸡枞(均值)" → "鸡枞"
3. ``prefix`` 参照名 = 修饰前缀 + 原名（11 条） —— "牛奶" ← "纯牛奶"

合计覆盖线上 1149 条中的 747 条（65%）。

⚠️ 三个踩过的坑（改规则前先看这里）
--------------------------------------------------------------------------
1. **括号里的"干/鲜/生/熟"是形态信息，绝不能丢**。
   无条件去括号会让 "米饭(生)"(350kcal) 配到 "米饭（蒸）"(116kcal)、
   "枸杞(干)"(350) 配到鲜枸杞(47) —— 把数值改得更错。
   （"均值/代表值"是聚合标记，不是形态差异，可以去。）

2. **不要做双向包含匹配**。"鸡肉" 会被 "鸡肉松"(440kcal) 吃掉、
   "辣椒油" 会被 "辣椒"(295kcal) 吃掉。只用 ``参照名.endswith(原名)``，
   即只接受"前缀修饰"，不接受"后缀追加"。

3. **同名多条要按典型程度挑**。CFCD 里"纯牛奶"有全脂/脱脂多条，
   默认取第一条会拿到脱脂(34kcal/脂肪0.3g)，而用户说"纯牛奶"通常指全脂。
   取舍逻辑在 ``build_cfcd_reference._name_score``（代表值 +100、特例形态 -60）。
"""

import json
import os
import re
from typing import Any, Dict, Optional, Tuple

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFCD_PATH = os.path.join(PROJ_ROOT, "data", "cfcd_reference.json")
REF_PATH = os.path.join(PROJ_ROOT, "data", "food_reference.json")

# 括号里出现这些词 = 形态差异，去掉括号会张冠李戴
_FORM_WORDS = ("干", "鲜", "生", "熟", "蒸", "煮", "炒", "炸",
               "冻", "罐头", "粉", "汁", "皮")
_PAREN = re.compile(r'[（(][^)）]*[)）]')

# 允许作为"修饰前缀"的字（参照名 = 前缀 + 原名）。
# 必须是**通用修饰**，不能是另一物种/另一食材：
#   纯牛奶 ← 牛奶 ✓   中华猕猴桃 ← 猕猴桃 ✓   大山楂 ← 山楂 ✓
#   毛核桃 ← 核桃 ✗（毛核桃是另一物种，184kcal vs 核桃干 646kcal）
#   鸡肉松 ← 鸡肉 ✗   牛肉松 ← 肉松 ✗   驴奶粉 ← 奶粉 ✗
_PREFIX_OK = ("纯", "鲜", "大", "小", "黄", "红", "白", "黑", "青", "紫",
              "中华", "水", "家", "野", "甜", "酸", "山", "海", "土", "洋",
              "结球", "光")

_NUMERIC_FIELDS = ("calorie", "protein", "carb", "fat", "diet_fiber",
                   "gi_value", "calcium", "folic_acid", "dha")

_index: Optional[Dict[str, Dict[str, Any]]] = None


def _read_json(path: str) -> Dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f).get("foods") or {}
    except Exception:
        return {}


def load(force: bool = False) -> Dict[str, Dict[str, Any]]:
    """合并两个参照集（CFCD 优先），只加载一次。"""
    global _index
    if _index is not None and not force:
        return _index
    merged: Dict[str, Dict[str, Any]] = {}
    merged.update(_read_json(REF_PATH))     # 低优先级先放
    merged.update(_read_json(CFCD_PATH))    # 国标覆盖
    _index = merged
    return _index


def reset() -> None:
    """仅供测试：清空缓存。"""
    global _index
    _index = None


def _strip_parens(name: str) -> Optional[str]:
    """去掉括号；括号里含形态词时返回 None（表示这个括号不能去）。"""
    m = _PAREN.search(name or "")
    if not m:
        return name
    if any(w in m.group(0) for w in _FORM_WORDS):
        return None
    return _PAREN.sub("", name).strip()


def lookup(name: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """三级匹配；返回 ``(记录, 命中方式)``，没命中返回 ``(None, "")``。"""
    idx = load()
    if not name or not idx:
        return None, ""

    if name in idx:
        return idx[name], "exact"

    stripped = _strip_parens(name)
    if stripped and stripped in idx:
        return idx[stripped], "strip"

    for base in (stripped, name):
        if not base or len(base) < 2:
            continue
        cands = [k for k in idx
                 if k.endswith(base) and k[:-len(base)] in _PREFIX_OK]
        if cands:
            return idx[min(cands, key=len)], "prefix"
    return None, ""


def apply(item: Dict[str, Any]) -> bool:
    """用参照值覆盖一条食物记录（只覆盖参照里有的字段）。"""
    rec, how = lookup(item.get("food_name") or "")
    if not rec:
        return False
    for key in _NUMERIC_FIELDS:
        v = rec.get(key)
        if v is not None:
            item[key] = float(v)
    # ⚠️ **不要覆盖 category**：health.db 的 category 是业务分类
    # （"蔬菜"/"水果"/"肉蛋类"，前端展示与筛选依赖它），而 CFCD 的 category
    # 是它的目录结构（"蔬菜类及其制品-嫩茎叶花菜类"）。两者不是一回事，
    # 混用会让前端出现一长串奇怪分类（2026-10-18 第 2 轮验证发现）。
    item["from_reference"] = True
    item["reference_source"] = rec.get("cfcd_name") or ""
    item["reference_match"] = how
    return True
