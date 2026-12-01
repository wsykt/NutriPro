# -*- coding: utf-8 -*-
"""跨语言候选筛查：发现值得核对的候选，不确认食物等价（docs/170）。

本版修订（推翻 docs/169 的四处判定）
------------------------------------
上一版把几件事判成了"明确冲突"，但证据不足：

| 上一版 | 本版 | 原因 |
|---|---|---|
| 菠菜 ↔ 冷凍菠菜：干鲜冲突 | **未知** | 冷冻是保存状态，与"干/鲜"不是同一维度；一侧未声明不构成冲突 |
| 玉米 ↔ 甜玉米：品种冲突 | **范围不一致** | "玉米"较宽、"甜玉米"较具体，是范围关系不是互斥 |
| 栗面南瓜 ↔ 栗子南瓜：品种冲突 | **未知** | 字面不同不能证明品种不同，需别名或品种证据 |
| 鲜南瓜 ↔ 南瓜平均值：明确冲突 | **统计对象差异（单列）** | 平均记录是统计口径，不是食物身份冲突 |

两条规则收紧
------------
1. **中文末字不能当中心词。** 它可以帮助召回排序，但不能据此确认或拒绝身份。
   `玉米油` 要靠**明确的加工产品信息**（名称含"油"这类产品中心词）区分，
   不能推广成"末字不同就是冲突"。
2. **名字相同是召回证据，但不足以确认身份。** 名称/别名本来就是身份线索，
   只是强度有限 —— 所以单列 `nameEvidence`，不混进字段判定。

判定尺度（四项）
----------------
`match` 一致 / `conflict` 明确冲突 / `scope_mismatch` 范围不一致 / `unknown` 未知

**只有两侧都有明确且互斥的信息，才判 conflict。**
一侧声明、另一侧没声明 → `unknown`（缺失不算一致，也不构成冲突）。

简繁转换只用于召回
------------------
**"枣→棗"是字形转换，"枣→紅棗"是语义别名，必须分开记。**
转换结果、工具、版本、原文都保留，且不用于确认身份。
"""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional

CANDIDATE_VERSION = "cross-language-candidate/v2"

# 七项身份字段。**「是否平均记录」不在其中** —— 那是统计对象差异，单列。
IDENTITY_FIELDS = ("品种", "部位", "生熟", "干鲜", "保存状态", "产品形态", "配料")

# 加工/保存状态由三个维度组成；**产品形态不在此列**。
# `玉米` vs `玉米油`：只说明产品范围不同，**不能**把左侧推成"未加工"。
PROCESSING_STATE_FIELDS = ("生熟", "干鲜", "保存状态")
FIELD_VERDICTS = ("match", "conflict", "scope_mismatch", "unknown")
VERDICT_LABELS = {"match": "一致", "conflict": "明确冲突",
                  "scope_mismatch": "范围不一致", "unknown": "未知"}

# 状态标记。只做**召回与提示**，不用于确认
MARKERS: Dict[str, Dict[str, List[str]]] = {
    "生熟": {
        "生": ["生", "raw"],
        "熟": ["熟", "煮", "蒸", "烤", "炒", "炸", "cooked", "boiled", "roasted",
               "fried", "steamed"],
    },
    # 干/鲜 是"含水/干燥状态"，与冷冻不是同一维度
    "干鲜": {
        "鲜": ["鲜", "新鮮", "fresh"],
        "干": ["乾", "干", "dried"],
    },
    # 保存状态单列：冷冻/冷藏不构成"与鲜互斥"
    "保存状态": {
        "冷冻": ["冷凍", "冷冻", "frozen"],
        "冷藏": ["冷藏", "refrigerated", "chilled"],
    },
    "配料": {
        "有机": ["有機", "有机", "organic"],
        "去皮": ["去皮", "peel"],
        "带壳": ["帶殼", "带壳", "in shell"],
        "加盐": ["加鹽", "加盐", "with salt", "salted"],
        "无糖": ["無糖", "无糖", "unsweetened"],
        "低脂": ["低脂", "low fat", "low-fat"],
        "调味": ["調味", "调味", "spiced", "seasoned"],
    },
}

# 部位中心词：**明确的部位信息**才用，且只有两侧都明确且互斥才判冲突
PART_HEADS = ("葉", "叶", "籽", "仁", "根", "莖", "茎", "花", "果肉")

# 加工产品中心词：名称明确是某种加工品时才算"产品形态"信息。
# 注意：这是**产品类别**判断，不是"末字不同"的推广。
# 加工产品后缀：**只在名称以此结尾时**才算产品形态信息。
# 不用"名称包含"——「栗面南瓜」的"面"是口感形容，不是面制品。
PROCESSED_PRODUCT_SUFFIXES = (
    "油", "粉", "汁", "醬", "酱", "麵", "面", "罐頭", "罐头",
    "餅乾", "饼干", "濃湯", "浓汤", "調理包", "调理包", "糖漿", "糖浆",
    "胚芽", "茶", "酒",
)

# 品种线索：括号内文字 + 明确品种词。
# 排除状态词（鲜/生/熟/冷凍/有機…），否则 (鲜) 会被当成品种。
_VARIETY_STOPWORDS = ("鲜", "鮮", "生", "熟", "冷凍", "冷冻", "有機", "有机",
                      "去皮", "帶殼", "带壳", "乾", "干")
VARIETY_WORDS = ("甜", "糯", "白", "紫", "紅", "红", "黃", "黄",
                 "日本", "台灣", "台湾", "栗子", "菊花", "水果")

AVERAGE_MARKERS = ("平均值", "均值", "average", "mean")

# ---------------------------------------------------------------- 简繁与别名

# **最小字形映射**：只覆盖本批出现的字，不是完整简繁表。
# 类型明确区分：字形转换（一字对一字）与语义别名（词级、需要出处）。
GLYPH_MAP_VERSION = "minimal-glyph-map/v1"
GLYPH_MAP = {
    "藥": "药", "棗": "枣", "紅": "红", "綠": "绿", "黃": "黄", "鮮": "鲜",
    "乾": "干", "蘿": "萝", "蔔": "卜", "蘭": "兰", "麥": "麦", "穀": "谷",
    "豬": "猪", "雞": "鸡", "蝦": "虾", "魚": "鱼", "貝": "贝", "類": "类",
    "調": "调", "濃": "浓", "醬": "酱", "麵": "面", "餅": "饼", "罐": "罐",
    "頭": "头", "湯": "汤", "葉": "叶", "臺": "台", "灣": "湾", "產": "产",
}

# 语义别名：词级，来源必须是某个来源自己的字段（不自由翻译）
SEMANTIC_ALIASES = [
    {"from": "紅棗", "to": "枣", "type": "semantic_alias",
     "provenance": "tw-tfda:D3100301 樣品名稱「國產紅棗」",
     "note": "紅棗是枣的常见称谓，属语义别名，不是字形转换"},
    {"from": "赤根菜", "to": "菠菜", "type": "semantic_alias",
     "provenance": "cn-cfcd-nlc:473 名称方括号「菠菜[赤根菜]」",
     "note": "来源自身给出的别名"},
]


def to_simplified(text: Optional[str]) -> Dict:
    """把繁体名转成简体，**保留原文与转换记录**，仅用于召回。"""
    original = text or ""
    converted = "".join(GLYPH_MAP.get(ch, ch) for ch in original)
    changed = [(a, b) for a, b in zip(original, converted) if a != b]
    return {
        "original": original,
        "converted": converted,
        "changedChars": [f"{a}→{b}" for a, b in changed],
        "tool": "builtin GLYPH_MAP",
        "toolVersion": GLYPH_MAP_VERSION,
        "type": "glyph_conversion",
        "usage": "仅用于召回，不用于确认身份",
    }


def semantic_aliases_for(term: str) -> List[Dict]:
    return [a for a in SEMANTIC_ALIASES if a["from"] == term or a["to"] == term]


# ---------------------------------------------------------------- 载入

def load_tfda(csv_path: Path) -> Dict[str, Dict]:
    foods: Dict[str, Dict] = {}
    with open(csv_path, encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            key = row["整合編號"]
            if key in foods:
                continue
            foods[key] = {
                "source": "tw-tfda", "id": key,
                "name": row["樣品名稱"],
                "nameEn": row["樣品英文名稱"],
                "alias": row["俗名"],
                "description": row["內容物描述"],
                "category": row["食品分類"],
                "dataCategory": row["資料類別"],
                "locator": f"20_2.csv 整合編號={key}",
            }
    return foods


def load_usda(json_path: Path) -> Dict[str, Dict]:
    data = json.loads(Path(json_path).read_text(encoding="utf-8"))
    foods: Dict[str, Dict] = {}
    for food in data.get("FoundationFoods", []):
        category = food.get("foodCategory")
        foods[str(food["fdcId"])] = {
            "source": "us-usda-fdc", "id": str(food["fdcId"]),
            "name": food.get("description"),
            "nameEn": food.get("description"),
            "alias": None,
            "description": category.get("description") if isinstance(category, dict) else None,
            "category": category.get("description") if isinstance(category, dict) else None,
            "dataCategory": food.get("dataType"),
            "locator": f"FoundationFoods fdcId={food['fdcId']}",
        }
    return foods


def load_cn(capture_files: List[Path]) -> Dict[str, Dict]:
    foods: Dict[str, Dict] = {}
    for path in capture_files:
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        blocks = re.split(r"\n(?=[^\n]*foodinfo/\d+\.html)", text)
        for block in blocks:
            url = re.search(r"foodinfo/(\d+)\.html", block)
            name_match = re.search(r"^L\d+:\s*#\s+([^#].*)$", block, re.MULTILINE)
            cat_match = re.search(r"^L\d+:\s*(食物类[:：].*)$", block, re.MULTILINE)
            if not (url and name_match):
                continue
            food_id = url.group(1)
            foods[food_id] = {
                "source": "cn-cfcd-nlc", "id": food_id,
                "name": name_match.group(1).strip(),
                "nameEn": None, "alias": None,
                "description": cat_match.group(1).strip() if cat_match else None,
                "category": cat_match.group(1).strip() if cat_match else None,
                "dataCategory": "单条记录",
                "locator": f"{path.name} foodinfo/{food_id}.html",
            }
    return foods


# ---------------------------------------------------------------- 名称工具

def _has_cjk(text: Optional[str]) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


# 核心名要剥离的"非品种"词：保存状态、平均标记、鲜度。
# 不剥离加工产品词（油/粉/汁…），那是产品形态信息。
_CORE_STRIP = ("平均值", "冷凍", "冷冻", "冷藏", "鲜", "新鮮")


def _cn_core(name: str) -> str:
    """去掉括号与状态词，取核心中文名。

    `冷凍菠菜` → `菠菜`：保存状态不是品种，不能让它造成"范围不一致"。
    """
    core = re.sub(r"[（(].*?[)）]", "", name or "")
    core = re.sub(r"[\[【].*?[\]】]", "", core).strip()
    for word in _CORE_STRIP:
        core = core.replace(word, "")
    return core.strip()


# 括号里的这些词是**状态/处理**，不是别名，不能拿去召回
_ALIAS_STOPWORDS = set(_VARIETY_STOPWORDS) | {
    "鲜", "鮮", "生", "熟", "冷凍", "冷冻", "冷藏", "去皮", "帶殼", "带壳",
    "均值", "平均值",
}


def cn_aliases(name: str) -> List[str]:
    """取括号里的**别名**（排除状态词）。`(鲜)` 不是别名。"""
    found = re.findall(r"[\[【]([^\]】]+)[\]】]", name or "")
    found += re.findall(r"[（(]([^)）]+)[)）]", name or "")
    out: List[str] = []
    for item in found:
        for part in re.split(r"[，,、]", item):
            part = part.strip()
            if part and part not in out and part not in _ALIAS_STOPWORDS:
                out.append(part)
    return out


def primary_en(food: Dict) -> Optional[str]:
    """英文主词：第一个分号/逗号片段。仅用于召回门控。"""
    text = food.get("nameEn") or food.get("name")
    if not text:
        return None
    parts = [p.strip().lower() for p in re.split(r"[;:/,]", text) if len(p.strip()) >= 3]
    return parts[0] if parts else None


# ---------------------------------------------------------------- 别名表

def build_alias_table(tfda: Dict[str, Dict]) -> Dict:
    table: Dict[str, Dict] = {}
    for food_id, food in tfda.items():
        english = (food.get("nameEn") or "").strip()
        if not english:
            continue
        for term in [t.strip().lower() for t in re.split(r"[;:/,]", english) if t.strip()]:
            entry = table.setdefault(term, {"english": term, "chineseNames": set(),
                                            "provenance": set()})
            entry["chineseNames"].add(food["name"])
            entry["provenance"].add(food_id)
    return {
        term: {"english": v["english"],
               "chineseNames": sorted(v["chineseNames"])[:6],
               "provenanceIds": sorted(v["provenance"])[:6],
               "provenanceCount": len(v["provenance"]),
               "origin": "TFDA 樣品名稱 ↔ 樣品英文名稱（同记录配对）"}
        for term, v in table.items()
    }


# ---------------------------------------------------------------- 召回

def recall(cn: Dict[str, Dict], usda: Dict[str, Dict], tfda: Dict[str, Dict],
           alias_table: Dict) -> List[Dict]:
    """三向召回。简繁转换**只在这里**用，且转换记录随候选一起保存。"""
    candidates: List[Dict] = []

    # CN ↔ TFDA：中文名包含（TFDA 名先转简体）
    for cn_food in cn.values():
        terms = [t for t in [_cn_core(cn_food["name"])] + cn_aliases(cn_food["name"]) if t]
        for term in terms:
            for tw_food in tfda.values():
                simplified = to_simplified(tw_food["name"])
                if term in simplified["converted"]:
                    basis = f"中文名包含「{term}」"
                    if simplified["changedChars"]:
                        basis += f"（简繁转换：{'、'.join(simplified['changedChars'])}）"
                    candidates.append(_pair(cn_food, tw_food, basis,
                                            "chinese_containment", simplified))

    # CN ↔ USDA：中文词 → TFDA 同中心词的英文主词 → USDA 英文主词
    usda_by_primary: Dict[str, List[Dict]] = {}
    for us_food in usda.values():
        key = primary_en(us_food)
        if key:
            usda_by_primary.setdefault(key, []).append(us_food)

    for cn_food in cn.values():
        terms = [t for t in [_cn_core(cn_food["name"])] + cn_aliases(cn_food["name"]) if t]
        for term in terms:
            english: Dict[str, List[str]] = {}
            for tw_food in tfda.values():
                tw_core = _cn_core(tw_food["name"])
                if not tw_core or term not in tw_core:
                    continue
                # 末字相同只作**召回**约束，不用于判定身份
                if tw_core[-1] != term[-1]:
                    continue
                key = primary_en(tw_food)
                if key:
                    english.setdefault(key, []).append(tw_food["id"])
            for key, provenance in english.items():
                for us_food in usda_by_primary.get(key, []):
                    candidates.append(_pair(
                        cn_food, us_food,
                        (f"中文「{term}」经 TFDA 中英配对（同末字，来源 {provenance[:2]}）"
                         f"得到英文主词「{key}」"), "alias_bridge", None))

    # USDA ↔ TFDA：英文主词相同
    tw_by_primary: Dict[str, List[Dict]] = {}
    for tw_food in tfda.values():
        key = primary_en(tw_food)
        if key:
            tw_by_primary.setdefault(key, []).append(tw_food)
    for us_food in usda.values():
        key = primary_en(us_food)
        if not key:
            continue
        for tw_food in tw_by_primary.get(key, []):
            candidates.append(_pair(us_food, tw_food,
                                    f"英文主词相同：{key}", "english_head", None))
    return candidates


def _pair(left: Dict, right: Dict, hit_basis: str, recall_type: str,
          conversion: Optional[Dict]) -> Dict:
    return {"left": left, "right": right, "hitBasis": hit_basis,
            "recallType": recall_type,
            "scriptConversion": conversion,
            "status": "candidate"}


# ---------------------------------------------------------------- 名称证据

def name_evidence(left: Dict, right: Dict,
                  recall_type: Optional[str] = None) -> Dict:
    """名称/别名是身份线索，但**强度有限**，单独记，不混进字段判定。"""
    # 名称证据比的是**去括号后的全名**，不是剥掉状态词的核心名 ——
    # 否则 菠菜 vs 冷凍菠菜 会被误判成"名称完全相同"
    def strip_brackets(name: str) -> str:
        text = re.sub(r"[（(].*?[)）]", "", name or "")
        return re.sub(r"[\[【].*?[\]】]", "", text).strip()

    left_core = strip_brackets(left.get("name") or "")
    right_core = strip_brackets(right.get("name") or "")
    evidence = {"type": "none", "strength": "none", "note": ""}

    if left_core and left_core == right_core:
        evidence = {"type": "exact_name", "strength": "moderate",
                    "note": "名称完全相同：是身份线索，但不足以确认（缺品种/状态信息）"}
    elif left_core and right_core and (left_core in right_core or right_core in left_core):
        evidence = {"type": "containment", "strength": "weak",
                    "note": "一方名称包含另一方：属范围关系，不能据此确认"}
    elif primary_en(left) and primary_en(left) == primary_en(right):
        evidence = {"type": "english_primary", "strength": "weak",
                    "note": "英文主词相同：跨语言线索，强度有限"}
    elif recall_type == "alias_bridge":
        evidence = {"type": "alias_bridge", "strength": "weak",
                    "note": "经 TFDA 中英配对桥接到英文主词：跨语言线索，强度有限"}
    elif recall_type == "chinese_containment":
        evidence = {"type": "chinese_containment", "strength": "weak",
                    "note": "中文名包含关系：属召回线索，强度有限"}
    return evidence


# ---------------------------------------------------------------- 字段判定

# 复合词里含标记字，但**不表示该状态**：餅乾≠干燥，花生≠生熟
MARKER_EXCLUSIONS = {
    "干鲜": ("餅乾", "饼干", "乾酪", "干酪", "豆乾", "豆干"),
    "生熟": ("花生", "生薑", "生姜", "生抽", "生菜"),
    "保存状态": (),
}


def _detect(text: Optional[str], field: str) -> Dict[str, List[str]]:
    found: Dict[str, List[str]] = {}
    cleaned = text or ""
    for word in MARKER_EXCLUSIONS.get(field, ()):
        cleaned = cleaned.replace(word, "　")   # 用占位符断开，避免残留字符被匹配
    lowered = cleaned.lower()
    for label, words in MARKERS.get(field, {}).items():
        hits = [w for w in words if w.lower() in lowered]
        if hits:
            found[label] = hits
    return found


def check_field(left: Dict, right: Dict, field: str) -> Dict:
    """四态判定。**只有两侧都有明确且互斥的信息才判 conflict。**"""
    left_marks = _detect(f"{left.get('name')} {left.get('nameEn')}", field)
    right_marks = _detect(f"{right.get('name')} {right.get('nameEn')}", field)

    if not left_marks and not right_marks:
        return {"verdict": "unknown", "detail": "两侧都未声明（缺失不算一致）"}
    if not left_marks or not right_marks:
        missing = "左侧" if not left_marks else "右侧"
        present = right_marks if not left_marks else left_marks
        return {"verdict": "unknown",
                "detail": f"{missing}未声明；另一侧为 {sorted(present)}"
                          "（一侧未声明不构成冲突）"}
    if set(left_marks) == set(right_marks):
        return {"verdict": "match", "detail": f"两侧标记一致：{sorted(left_marks)}"}
    return {"verdict": "conflict",
            "detail": f"两侧均明确且互斥：左={sorted(left_marks)} 右={sorted(right_marks)}"}


def _variety_hints(food: Dict) -> set:
    """品种线索：括号内文字（排除状态词）+ 明确品种词。"""
    name = food.get("name") or ""
    hints: set = set()
    for raw in re.findall(r"[（(]([^)）]{1,20})[)）]", name):
        if raw in _VARIETY_STOPWORDS:
            continue
        hints.add(raw)
    for word in VARIETY_WORDS:
        if word in name:
            hints.add(word)
    return hints


def check_variety(left: Dict, right: Dict) -> Dict:
    """品种：区分"范围不一致"与"明确冲突"。

    字面不同**不证明**品种不同 —— 需要别名或品种证据。
    """
    left_hints, right_hints = _variety_hints(left), _variety_hints(right)
    left_core = _cn_core(left.get("name") or "")
    right_core = _cn_core(right.get("name") or "")

    if left_hints and right_hints:
        if left_hints == right_hints:
            return {"verdict": "match", "detail": f"品种线索一致：{sorted(left_hints)}"}
        if left_hints & right_hints:
            return {"verdict": "match",
                    "detail": f"品种线索有交集：{sorted(left_hints & right_hints)}"}
        if any(a in b or b in a for a in left_hints for b in right_hints):
            return {"verdict": "scope_mismatch",
                    "detail": f"品种线索为包含关系：{sorted(left_hints)} vs {sorted(right_hints)}"}
        return {"verdict": "unknown",
                "detail": (f"品种线索字面不同（{sorted(left_hints)} vs {sorted(right_hints)}），"
                           "但字面不同不证明品种不同，需别名或品种证据")}

    if left_core and right_core and left_core != right_core:
        if left_core in right_core or right_core in left_core:
            broad, narrow = sorted([left_core, right_core], key=len)
            return {"verdict": "scope_mismatch",
                    "detail": f"「{broad}」较宽、「{narrow}」较具体：范围不一致，待确认"}
    return {"verdict": "unknown", "detail": "至少一侧没有品种线索（缺失不算一致）"}


def check_part(left: Dict, right: Dict) -> Dict:
    """部位：只有两侧都明确且互斥才判冲突。"""
    def parts(food: Dict) -> set:
        # 只看核心名：括号里的别名（如 赤根菜）不是部位声明
        core = _cn_core(food.get("name") or "")
        return {h for h in PART_HEADS if h in core}

    left_parts, right_parts = parts(left), parts(right)
    if not left_parts and not right_parts:
        return {"verdict": "unknown", "detail": "两侧都未声明部位"}
    if not left_parts or not right_parts:
        return {"verdict": "unknown", "detail": "一侧未声明部位（缺失不算一致）"}
    if left_parts == right_parts:
        return {"verdict": "match", "detail": f"部位一致：{sorted(left_parts)}"}
    return {"verdict": "conflict",
            "detail": f"部位均明确且互斥：左={sorted(left_parts)} 右={sorted(right_parts)}"}


def check_product_form(left: Dict, right: Dict) -> Dict:
    """产品形态（原料 / 油 / 粉 / 汁 / 罐头 …）。

    与"加工状态"是两件事
    --------------------
    `玉米油` 明确是油类产品，`玉米` 不是 —— 这能说明**两者名称指向的产品范围有差异**，
    但**不能**把 `玉米` 推成"未加工"，再判两侧加工状态互斥。

    所以：
    - 两侧都是明确的**不同**产品（油 vs 粉）→ `conflict`
    - 一侧是产品、另一侧不是 → **`scope_mismatch`**（原料 vs 加工品，范围不同）
    - 只有一侧或都没有产品信息 → `unknown`
    """
    def product_heads(food: Dict) -> set:
        name = (food.get("name") or "").strip()
        return {h for h in PROCESSED_PRODUCT_SUFFIXES if name.endswith(h)}

    left_heads, right_heads = product_heads(left), product_heads(right)
    if left_heads and right_heads:
        if left_heads == right_heads:
            return {"verdict": "match", "detail": f"同为加工品：{sorted(left_heads)}"}
        return {"verdict": "conflict",
                "detail": f"两侧均为不同加工品：左={sorted(left_heads)} 右={sorted(right_heads)}"}
    if left_heads or right_heads:
        side = "右侧" if right_heads else "左侧"
        heads = right_heads or left_heads
        return {"verdict": "scope_mismatch",
                "detail": (f"{side}名称明确是加工产品（{sorted(heads)}），另一侧不是；"
                           "**产品范围不同**，但这不等于另一侧是"
                           "「未加工」，也不构成加工状态互斥")}
    return {"verdict": "unknown", "detail": "两侧都没有明确的产品形态信息"}


# ---------------------------------------------------------------- 汇总判定

def identity_review(candidate: Dict) -> Dict:
    """七项身份字段 + 统计对象（单列）+ 名称证据（单列）。"""
    left, right = candidate["left"], candidate["right"]
    fields = {
        "品种": check_variety(left, right),
        "部位": check_part(left, right),
        "生熟": check_field(left, right, "生熟"),
        "干鲜": check_field(left, right, "干鲜"),
        "保存状态": check_field(left, right, "保存状态"),
        "产品形态": check_product_form(left, right),
        "配料": check_field(left, right, "配料"),
    }

    counts = {v: 0 for v in FIELD_VERDICTS}
    for item in fields.values():
        counts[item["verdict"]] += 1

    # 统计对象差异：单列，**不算身份冲突**
    def is_average(food: Dict) -> bool:
        return (any(m in (food.get("name") or "") for m in AVERAGE_MARKERS)
                or (food.get("dataCategory") or "") == "樣品平均值")

    left_avg, right_avg = is_average(left), is_average(right)
    record_type = {
        "verdict": "match" if left_avg == right_avg else "different",
        "leftIsAverage": left_avg,
        "rightIsAverage": right_avg,
        "detail": ("两侧均为平均记录" if left_avg and right_avg else
                   "两侧均为单条记录" if not left_avg and not right_avg else
                   "一侧为平均记录、一侧为单条记录：这是**统计对象差异**，不是食物身份冲突"),
        "note": "统计口径差异，单列；不参与身份冲突判定",
    }

    # 加工/保存状态汇总：只有这三项才算"加工状态"
    state_verdicts = {f: fields[f]["verdict"] for f in PROCESSING_STATE_FIELDS}
    processing_state = {
        "dimensions": state_verdicts,
        "note": ("加工/保存状态只由 生熟/干鲜/保存状态 三项构成；"
                 "**产品形态不同不能推出加工状态互斥**"),
        "anyConflict": any(v == "conflict" for v in state_verdicts.values()),
        "allUnknown": all(v == "unknown" for v in state_verdicts.values()),
    }

    # 排序：只用身份字段的一致/冲突；scope_mismatch 不加不减
    score = counts["match"] * 2 - counts["conflict"] * 3

    return {
        "fields": fields,
        "counts": counts,
        "recordType": record_type,
        "processingState": processing_state,
        "nameEvidence": name_evidence(left, right, candidate.get("recallType")),
        "score": score,
        "rankingBasis": ("身份字段：一致×2 − 明确冲突×3；范围不一致不加不减；"
                         "「是否平均记录」单列不计分；"
                         "名称证据单列且强度有限；**不使用营养数值接近程度**"),
        "blocking": [f"{k}（{VERDICT_LABELS[v['verdict']]}）: {v['detail']}"
                     for k, v in fields.items() if v["verdict"] != "match"],
    }


# ---------------------------------------------------------------- 复核挑选

REVIEW_SELECTION = [
    ("cn-cfcd-nlc", "473", "tw-tfda", "E5000101", "同名；检查是否只有名称证据"),
    ("cn-cfcd-nlc", "473", "tw-tfda", "E5000301", "冷冻 vs 鲜：是否应判冲突"),
    ("cn-cfcd-nlc", "473", "us-usda-fdc", "1999632", "别名桥召回，成熟度未声明"),
    ("cn-cfcd-nlc", "292", "tw-tfda", "A0400301", "上位名 vs 具体品种"),
    ("cn-cfcd-nlc", "292", "us-usda-fdc", "2710826", "唯一有判别性一致的候选"),
    ("cn-cfcd-nlc", "435", "tw-tfda", "E6300103", "品种线索字面接近"),
    ("cn-cfcd-nlc", "426", "tw-tfda", "E63001", "平均记录：统计对象差异"),
    ("us-usda-fdc", "323505", "tw-tfda", "E3000501", "一侧有機、一侧未声明"),
]

# 上一版（docs/169）发布的判定，用于对照
BEFORE_VERDICTS = {
    ("cn-cfcd-nlc", "473", "tw-tfda", "E5000101"): {"category": "信息不足", "干鲜": "unknown", "品种": "unknown"},
    ("cn-cfcd-nlc", "473", "tw-tfda", "E5000301"): {"category": "明确冲突", "干鲜": "conflict"},
    ("cn-cfcd-nlc", "473", "us-usda-fdc", "1999632"): {"category": "信息不足"},
    ("cn-cfcd-nlc", "292", "tw-tfda", "A0400301"): {"category": "明确冲突", "品种": "conflict"},
    ("cn-cfcd-nlc", "292", "us-usda-fdc", "2710826"): {"category": "可能对应", "干鲜": "match"},
    ("cn-cfcd-nlc", "435", "tw-tfda", "E6300103"): {"category": "明确冲突", "品种": "conflict"},
    ("cn-cfcd-nlc", "426", "tw-tfda", "E63001"): {"category": "明确冲突", "是否平均记录": "conflict"},
    ("us-usda-fdc", "323505", "tw-tfda", "E3000501"): {"category": "信息不足"},
}


# ---------------------------------------------------------------- 诊断集选样
#
# **选样只看名称文本，不看检测器输出** —— 否则会形成自证。
DIAGNOSTIC_RULES = [
    {"id": "R1", "name": "明确状态冲突",
     "expect": "明确冲突",
     "criterion": "两侧都声明了 生熟/干鲜/保存状态 中的同一维度，且取值不同"},
    {"id": "R2", "name": "范围不一致",
     "expect": "范围不一致",
     "criterion": "一侧去括号名称是另一侧的**真子串**（长度差≥1），且两侧都不是加工品名"},
    {"id": "R3", "name": "产品形态差异",
     "expect": "范围不一致",
     "criterion": "恰有一侧名称以加工产品后缀结尾"},
    {"id": "R4", "name": "信息不足",
     "expect": "信息不足",
     "criterion": ("去括号后名称**完全相同**，且核心名里没有品种/部位线索、"
                   "两侧都不是加工品名（名称相同但细节全缺）")},
]


def _strip_brackets(name: str) -> str:
    text = re.sub(r"[（(].*?[)）]", "", name or "")
    return re.sub(r"[\[【].*?[\]】]", "", text).strip()


def _state_signature(food: Dict) -> Dict[str, set]:
    text = f"{food.get('name')} {food.get('nameEn')}"
    return {f: set(_detect(text, f)) for f in PROCESSING_STATE_FIELDS}


def classify_by_rule(left: Dict, right: Dict) -> Optional[str]:
    """只看名称文本判断这对照属于哪条规则。**不读判定结果。**"""
    left_state, right_state = _state_signature(left), _state_signature(right)

    # R1：同一维度两侧都声明且不同
    for field in PROCESSING_STATE_FIELDS:
        if left_state[field] and right_state[field] and left_state[field] != right_state[field]:
            return "R1"

    left_name = _strip_brackets(left.get("name") or "")
    right_name = _strip_brackets(right.get("name") or "")
    left_prod = {h for h in PROCESSED_PRODUCT_SUFFIXES if (left.get("name") or "").endswith(h)}
    right_prod = {h for h in PROCESSED_PRODUCT_SUFFIXES if (right.get("name") or "").endswith(h)}

    # R3：恰有一侧是加工品
    if bool(left_prod) != bool(right_prod):
        return "R3"

    # R4：名称完全相同，且核心名里没有品种/部位线索（名称相同但细节全缺）
    # 放在 R2 之前 —— 否则"同名"会被"包含关系"抢走
    if left_name and left_name == right_name and not left_prod and not right_prod:
        left_core, right_core = _cn_core(left_name), _cn_core(right_name)
        if not _variety_hints_from_core(left_core) and not _variety_hints_from_core(right_core):
            return "R4"

    # R2：真子串且都不是加工品
    if left_name and right_name and left_name != right_name and not left_prod and not right_prod:
        if left_name in right_name or right_name in left_name:
            return "R2"
    return None


def _variety_hints_from_core(core: str) -> set:
    """只看核心名的品种线索（括号内别名不算品种）。"""
    return {w for w in VARIETY_WORDS if w in (core or "")}


def select_diagnostic_pairs(candidates: List[Dict],
                            per_rule=1) -> List[Dict]:
    """按固定规则选诊断样本。排序确定，可重放。

    `per_rule` 可以是整数（每条规则取几对），也可以是 {规则id: 数量}。
    """
    quota = ({r["id"]: per_rule for r in DIAGNOSTIC_RULES}
             if isinstance(per_rule, int) else dict(per_rule))
    ordered = sorted(candidates,
                     key=lambda c: (c["left"]["source"], c["left"]["id"],
                                    c["right"]["source"], c["right"]["id"]))
    picked: Dict[str, List[Dict]] = {r["id"]: [] for r in DIAGNOSTIC_RULES}
    for item in ordered:
        rule = classify_by_rule(item["left"], item["right"])
        if not rule or len(picked[rule]) >= quota.get(rule, 0):
            continue
        picked[rule].append(item)

    out = []
    for rule in DIAGNOSTIC_RULES:
        for item in picked[rule["id"]]:
            actual = _category_of(item)
            out.append({
                "ruleId": rule["id"], "ruleName": rule["name"],
                "criterion": rule["criterion"],
                "expected": rule["expect"], "actual": actual,
                "match": rule["expect"] == actual,
                "left": item["left"], "right": item["right"],
                "hitBasis": item["hitBasis"],
                "fields": item["fields"],
                "processingState": item.get("processingState"),
                "recordType": item.get("recordType"),
                "nameEvidence": item.get("nameEvidence"),
                "counts": item["counts"], "score": item["score"],
            })
    return out


def _category_of(item: Dict) -> str:
    if item["counts"]["conflict"]:
        return "明确冲突"
    if item["counts"]["scope_mismatch"]:
        return "范围不一致"
    if item["counts"]["match"]:
        return "可能对应"
    return "信息不足"


def select_review_pairs(report: Dict,
                        selection: Optional[List] = None) -> List[Dict]:
    selection = selection or REVIEW_SELECTION
    index = {(c["left"]["source"], c["left"]["id"],
              c["right"]["source"], c["right"]["id"]): c
             for c in report["candidates"]}
    picked = []
    for left_source, left_id, right_source, right_id, reason in selection:
        key = (left_source, left_id, right_source, right_id)
        item = index.get(key)
        if not item:
            picked.append({"missing": True, "reason": reason, "key": list(key)})
            continue

        category = _category_of(item)

        before = BEFORE_VERDICTS.get(key, {})
        changes = {}
        if before.get("category") and before["category"] != category:
            changes["category"] = {"from": before["category"], "to": category}
        for field, old in before.items():
            if field == "category":
                continue
            new = item["fields"][field]["verdict"] if field in item["fields"] else None
            if new and old != new:
                changes[field] = {"from": old, "to": new}

        picked.append({**item, "category": category,
                       "selectionReason": reason,
                       "changesFromPrevious": changes})
    return picked


def build_report(cn: Dict, usda: Dict, tfda: Dict) -> Dict:
    alias_table = build_alias_table(tfda)
    candidates = recall(cn, usda, tfda, alias_table)

    seen, unique = set(), []
    for item in candidates:
        key = (item["left"]["source"], item["left"]["id"],
               item["right"]["source"], item["right"]["id"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)

    reviewed = [{**item, **identity_review(item)} for item in unique]
    reviewed.sort(key=lambda x: -x["score"])

    covered_cn = {c["left"]["id"] for c in reviewed
                  if c["left"]["source"] == "cn-cfcd-nlc"}
    missed = [{"id": k, "name": v["name"],
               "reason": "简繁字形差异已通过最小字形映射处理；仍未被召回说明"
                         "名称、别名与英文名三层都未命中"}
              for k, v in cn.items() if k not in covered_cn]

    grouped: Dict[str, List[str]] = {}
    for item in reviewed:
        if item["left"]["source"] == "cn-cfcd-nlc":
            grouped.setdefault(item["left"]["id"], []).append(
                f"{item['right']['source']}:{item['right']['id']}")

    return {
        "candidateVersion": CANDIDATE_VERSION,
        "scope": {
            "cn": f"仅已采集 {len(cn)} 条页面（本地无 CN 全量原件）",
            "usda": f"本地全量 {len(usda)} 条（Foundation 2026-10）",
            "tfda": f"本地全量 {len(tfda)} 条（2026-10-05 CSV）",
            "note": ("CN 侧只有已采集页面，因此 CN 相关候选必然不完整；"
                     "USDA↔TFDA 可在全量范围内召回。"
                     "**从完整原件找候选不等于已经扩充 staging**"),
        },
        "scriptConversion": {
            "tool": "builtin GLYPH_MAP",
            "version": GLYPH_MAP_VERSION,
            "glyphPairs": len(GLYPH_MAP),
            "semanticAliases": SEMANTIC_ALIASES,
            "usage": "仅用于召回；字形转换与语义别名分开记录",
        },
        "aliasTable": {"size": len(alias_table),
                       "origin": "TFDA 樣品名稱 ↔ 樣品英文名稱（同记录配对）",
                       "usage": "仅用于召回，不用于确认身份"},
        "candidateCount": len(reviewed),
        "reviewPairs": select_review_pairs({"candidates": reviewed}),
        "candidates": reviewed,
        "multiRecordFoods": grouped,
        "cnFoodsWithoutCandidate": missed,
        "rules": {
            "noAutoConfirm": "候选状态恒为 candidate，不写入已确认映射",
            "noNutrientEvidence": "不使用营养数值接近程度证明身份",
            "categoryAuxiliary": "分类只作辅助信号，不因分类名称不同直接排除",
            "missingIsNotMatch": "身份字段缺失记 unknown，不记 match",
            "conflictNeedsBothSides": "只有两侧都有明确且互斥的信息才判 conflict",
            "nameIsWeakEvidence": "名称/别名是身份线索，强度有限，不足以确认",
            "glyphNotSemantic": "字形转换（枣→棗）与语义别名（枣→紅棗）分开记",
        },
    }
