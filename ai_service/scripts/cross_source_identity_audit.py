#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""跨来源身份层证据审计（WP-09，对应 docs/179 §10）。

要解决的问题
------------
docs/179 §10：在建立「同一食物跨来源数值对照」之前，必须先补**身份层证据**
（别名 / 学名 / 加工状态 + 官方交叉对照）。没有这层证据时把不同食物当同一实体，
后续任何数值比较都不成立。

做法
----
1. `config/source_identity_map.json` 是**声明**：每个条目写清来源、官方编号、
   原始名、别名、学名/官方英文名、加工状态、产品形态，并记录字段出处。
2. 本脚本是**核验**：逐条回到来源原件重读同一编号，重算同一组字段并与声明比对。
   任何一处对不上都判 `mismatch`；本地文件里找不到该编号判 `unmatched`（未匹配）。
3. 配对部分只调用既有身份判定（`services.cross_language_candidates.identity_review`），
   输出七项字段的四态判定与阻断项，**不产出任何跨来源数值比较结论**。

边界（写死，不做）
------------------
- 不推断学名：来源没有学名字段就记 `not_provided`，不翻译、不补全。
- 不推断官方编号：CN 本地捕获页只有页面 id，记 `not_provided`，不当成官方编号。
- 不猜加工状态：只从来源自身状态字段/名称标记提取，并保留原文片段。
- 不写营养数值、不做平均/差值/排名/补值。

用法
----
    python ai_service/scripts/cross_source_identity_audit.py            # 重建声明 + 核验
    python ai_service/scripts/cross_source_identity_audit.py --audit    # 只核验既有声明
    python ai_service/scripts/cross_source_identity_audit.py --out test_results/wp09-identity
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

AI_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = AI_ROOT.parent
if str(AI_ROOT) not in sys.path:
    sys.path.insert(0, str(AI_ROOT))

from services.cross_language_candidates import (  # noqa: E402
    MARKERS,
    PROCESSED_PRODUCT_SUFFIXES,
    _detect,
    identity_review,
)

MAP_VERSION = "source-identity-map/v1"
AUDIT_VERSION = "cross-source-identity-audit/v1"

PROCESSING_DIMENSIONS = ("生熟", "干鲜", "保存状态")
STATE_LABELS = {
    "match": "一致",
    "conflict": "明确冲突",
    "scope_mismatch": "范围不一致",
    "unknown": "未知",
}
MATCH_LABELS = {
    "verified": "已核",
    "unmatched": "未匹配",
    "mismatch": "证据不一致",
}

# 来源定义。字段映射写在这里，核验时按同一映射回读，避免两套口径。
SOURCES: Dict[str, Dict] = {
    "tw-tfda": {
        "datasetLabel": "TFDA 台灣食品成分資料庫 · 20_2.csv",
        "kind": "tfda_csv",
        "file": "test_results/s2-tfda-20261102/20_2.csv",
        "idField": "整合編號",
        "identityFields": {
            "originalName": "樣品名稱",
            "aliases": "俗名",
            "englishName": "樣品英文名稱",
            "scientificName": "（来源无学名字段）",
            "processingState": "內容物描述",
            "officialCode": "整合編號",
            "dataCategory": "資料類別",
            "category": "食品分類",
        },
    },
    "us-usda-fdc": {
        "datasetLabel": "USDA FoodData Central · Foundation Foods (2026-10-29)",
        "kind": "usda_json",
        "file": "test_results/s2-usda-foundation-20261029/"
                "FoodData_Central_foundation_food_json_2026-10-29.json",
        "idField": "fdcId",
        "identityFields": {
            "originalName": "description",
            "aliases": "（来源无别名/俗名字段）",
            "englishName": "description",
            "scientificName": "scientificName",
            "processingState": "description（状态词只在描述文本里）",
            "officialCode": "fdcId + ndbNumber",
            "dataCategory": "dataType",
            "category": "foodCategory.description",
        },
    },
    "cn-cfcd-nlc": {
        "datasetLabel": "中国食物成分表（本地已采集页面，非全量原件）",
        "kind": "cn_capture",
        "file": "test_results/official-food-crawl-20261102/tool-batch-1.txt,"
                "test_results/official-food-crawl-20261102/tool-batch-2.txt",
        "idField": "foodinfo 页面 id（非官方编号）",
        "identityFields": {
            "originalName": "# 标题行",
            "aliases": "名称方括号",
            "englishName": "（来源无英文字段）",
            "scientificName": "（来源无学名字段）",
            "processingState": "名称状态词",
            "officialCode": "（捕获页未保留官方编号）",
            "dataCategory": "（固定为单条记录）",
            "category": "食物类/亚类行",
        },
    },
}

# 选样：docs/170/171 已做身份核对的编号 + docs/171 §5 最小数据集 6 条。
SELECTION: Dict[str, List[str]] = {
    "tw-tfda": [
        "E3100101", "E0200101", "E0100101", "E2100201", "E4800201", "E5900101",
        "E5000101", "E5000301", "A0400301", "A0410101", "A0400101", "A0410201",
        "D3100301", "D3100401", "E6300103", "E63001", "E3000501",
    ],
    "us-usda-fdc": ["2710826", "746764", "1999632", "323505"],
    "cn-cfcd-nlc": ["292", "525", "473", "426", "674", "435"],
}
SELECTION_BASIS = ("docs/170 §6 复核挑选、docs/171 §2 诊断集、docs/171 §5 最小数据集；"
                   "不新增采集，选样只看编号，不看判定结果")

# 配对：沿用 docs/170/171 的复核配对，本脚本只重算、不新增配对。
PAIRS: List[Dict] = [
    {"pairId": "p01", "left": ("cn-cfcd-nlc", "473"), "right": ("tw-tfda", "E5000101"),
     "basis": "docs/171 §2 R4：同名但是否只有名称证据"},
    {"pairId": "p02", "left": ("cn-cfcd-nlc", "473"), "right": ("tw-tfda", "E5000301"),
     "basis": "docs/170 §1：鲜 vs 冷冻是否应判冲突"},
    {"pairId": "p03", "left": ("cn-cfcd-nlc", "473"), "right": ("us-usda-fdc", "1999632"),
     "basis": "docs/170 §1：别名桥召回，成熟度未声明"},
    {"pairId": "p04", "left": ("cn-cfcd-nlc", "292"), "right": ("tw-tfda", "A0400301"),
     "basis": "docs/171 §2 R2：上位名 vs 具体品种"},
    {"pairId": "p05", "left": ("cn-cfcd-nlc", "292"), "right": ("us-usda-fdc", "2710826"),
     "basis": "docs/171 §6：唯一有判别性一致的候选"},
    {"pairId": "p06", "left": ("cn-cfcd-nlc", "435"), "right": ("tw-tfda", "E6300103"),
     "basis": "docs/170 §1：品种线索字面接近"},
    {"pairId": "p07", "left": ("cn-cfcd-nlc", "426"), "right": ("tw-tfda", "E63001"),
     "basis": "docs/170 §2：平均记录属统计对象差异"},
    {"pairId": "p08", "left": ("us-usda-fdc", "323505"), "right": ("tw-tfda", "E3000501"),
     "basis": "docs/170 §1：一侧有機、一侧未声明"},
]

REQUIRED_COLUMNS = ("来源", "原始名", "别名", "学名/官方名", "加工状态", "官方编号", "匹配状态")

# 字段形态（docs/179 §2 的「字段形态不同」）：决定身份证据能到什么程度。
#   field        —— 来源有独立字段可直接取
#   text_only    —— 只能从自由文本里读状态词（非独立字段）
#   not_provided —— 来源没有该字段
FIELD_FORM: Dict[str, Dict[str, str]] = {
    "tw-tfda": {"官方编号": "field", "原始名": "field", "别名": "field",
                "官方英文名": "field", "学名": "not_provided", "加工状态": "field"},
    "us-usda-fdc": {"官方编号": "field", "原始名": "field", "别名": "not_provided",
                    "官方英文名": "field", "学名": "field", "加工状态": "text_only"},
    "cn-cfcd-nlc": {"官方编号": "not_provided", "原始名": "field", "别名": "field",
                    "官方英文名": "not_provided", "学名": "not_provided",
                    "加工状态": "text_only"},
}
FIELD_FORM_LABELS = {"field": "独立字段", "text_only": "仅自由文本", "not_provided": "无字段"}
CORE_DIMENSIONS = ("官方编号", "原始名", "加工状态")


# ---------------------------------------------------------------- 基础工具

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _strip_brackets(name: str) -> str:
    text = re.sub(r"[（(].*?[)）]", "", name or "")
    return re.sub(r"[\[【].*?[\]】]", "", text).strip()


def _split_aliases(text: Optional[str]) -> List[str]:
    if not text:
        return []
    parts = re.split(r"[,，、;；]", text)
    out: List[str] = []
    for part in parts:
        part = part.strip()
        if part and part not in out:
            out.append(part)
    return out


def _cn_square_aliases(name: str) -> List[str]:
    """CN 命名约定的**方括号**才是别名，圆括号是状态/口感（如 `(鲜)`、`(栗面)`）。

    只取方括号，避免把「栗面」这类口感形容记成别名（docs/170 §1）。
    """
    out: List[str] = []
    for item in re.findall(r"[\[【]([^\]】]+)[\]】]", name or ""):
        for part in re.split(r"[，,、]", item):
            part = part.strip()
            if part and part not in out:
                out.append(part)
    return out


def _grab(text: str, label: str) -> Optional[str]:
    match = re.search(rf"{label}[:：]\s*([^;；]*)", text or "")
    return match.group(1).strip() if match else None


def _product_form(name: str) -> Optional[List[str]]:
    """产品形态：只看名称**后缀**（docs/171 §1）。返回 None 表示未声明。"""
    core = _strip_brackets(name)
    heads = sorted({h for h in PROCESSED_PRODUCT_SUFFIXES if core.endswith(h)})
    return heads or None


def _dimensions(text: str) -> Dict[str, List[str]]:
    """加工状态三维 + 配料/处理标记，词表复用 services 层，避免两份漂移。"""
    text = text or ""
    dims = {field: sorted(_detect(text, field)) for field in PROCESSING_DIMENSIONS}
    dims["配料"] = sorted(_detect(text, "配料"))
    return dims


def _state_text(dims: Dict[str, List[str]]) -> str:
    labels = []
    for field in PROCESSING_DIMENSIONS:
        if dims.get(field):
            labels.append("、".join(dims[field]))
    return "；".join(labels) if labels else "未声明"


# ---------------------------------------------------------------- 读取来源

def load_tfda(path: Path, codes: List[str]) -> Dict[str, Dict]:
    """按整合編號取**首条**记录（同一食物每个分析项一行，身份字段相同）。"""
    wanted = set(codes)
    found: Dict[str, Dict] = {}
    with open(path, encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            code = row.get("整合編號")
            if code in wanted and code not in found:
                found[code] = {
                    "name": (row.get("樣品名稱") or "").strip(),
                    "aliasRaw": row.get("俗名"),
                    "nameEn": (row.get("樣品英文名稱") or "").strip() or None,
                    "scientificName": None,
                    "description": (row.get("內容物描述") or "").strip(),
                    "dataCategory": (row.get("資料類別") or "").strip(),
                    "category": (row.get("食品分類") or "").strip(),
                    "ndbNumber": None,
                    "locator": f"20_2.csv 整合編號={code}",
                }
    return found


def load_usda(path: Path, codes: List[str]) -> Dict[str, Dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    wanted = set(codes)
    found: Dict[str, Dict] = {}
    for food in data.get("FoundationFoods", []):
        key = str(food.get("fdcId"))
        if key not in wanted:
            continue
        category = food.get("foodCategory")
        description = (food.get("description") or "").strip()
        found[key] = {
            "name": description,
            "aliasRaw": None,
            "nameEn": description or None,
            "scientificName": (food.get("scientificName") or None),
            "description": description,
            "dataCategory": food.get("dataType"),
            "category": category.get("description") if isinstance(category, dict) else None,
            "ndbNumber": food.get("ndbNumber"),
            "locator": f"FoundationFoods fdcId={key}",
        }
    return found


def load_cn(paths: List[Path], codes: List[str]) -> Dict[str, Dict]:
    wanted = set(codes)
    found: Dict[str, Dict] = {}
    for path in paths:
        if not path.exists():
            continue
        blocks = re.split(r"\n(?=[^\n]*foodinfo/\d+\.html)", path.read_text(encoding="utf-8"))
        for block in blocks:
            url = re.search(r"foodinfo/(\d+)\.html", block)
            name_match = re.search(r"^L\d+:\s*#\s+([^#].*)$", block, re.MULTILINE)
            if not (url and name_match):
                continue
            food_id = url.group(1)
            if food_id not in wanted or food_id in found:
                continue
            cat_match = re.search(r"^L\d+:\s*(食物类[:：].*)$", block, re.MULTILINE)
            found[food_id] = {
                "name": name_match.group(1).strip(),
                "aliasRaw": None,
                "nameEn": None,
                "scientificName": None,
                "description": cat_match.group(1).strip() if cat_match else None,
                "dataCategory": "单条记录",
                "category": cat_match.group(1).strip() if cat_match else None,
                "ndbNumber": None,
                "locator": f"{path.name} foodinfo/{food_id}.html",
            }
    return found


def load_source(source: str, codes: List[str]) -> Dict[str, Dict]:
    spec = SOURCES[source]
    if spec["kind"] == "tfda_csv":
        return load_tfda(REPO_ROOT / spec["file"], codes)
    if spec["kind"] == "usda_json":
        return load_usda(REPO_ROOT / spec["file"], codes)
    paths = [REPO_ROOT / p.strip() for p in spec["file"].split(",")]
    return load_cn(paths, codes)


# ---------------------------------------------------------------- 声明（证据条目）

def declare_entry(source: str, code: str, record: Optional[Dict]) -> Dict:
    """把来源记录转成身份证据条目。**字段值一律逐字取自来源**。"""
    if record is None:
        return {
            "entryId": f"{source}:{code}",
            "source": source,
            "declared": None,
            "note": f"本地来源文件中找不到编号 {code}；不填充任何猜测值",
        }

    name = record["name"] or ""
    if source == "tw-tfda":
        aliases = _split_aliases(record.get("aliasRaw"))
        alias_status = "provided" if aliases else "not_provided"
        official_code, official_status = code, "provided"
        state_text = record.get("description") or ""
        state_evidence = {
            "field": "內容物描述",
            "raw": state_text,
            "sampleState": _grab(state_text, "樣品狀態"),
            "preparation": _grab(state_text, "前處理描述"),
        }
    elif source == "us-usda-fdc":
        aliases, alias_status = [], "not_provided"
        official_code, official_status = code, "provided"
        state_text = record.get("description") or ""
        state_evidence = {
            "field": "description（来源无状态字段，状态词只在文本里）",
            "raw": state_text,
            "sampleState": None,
            "preparation": None,
        }
    else:  # cn-cfcd-nlc
        aliases = _cn_square_aliases(name)
        alias_status = "provided" if aliases else "not_provided"
        official_code, official_status = None, "not_provided"
        state_text = f"{name} {record.get('description') or ''}"
        state_evidence = {
            "field": "名称 + 食物类/亚类行（捕获页无状态字段）",
            "raw": state_text,
            "localPageId": code,
            "note": "foodinfo 页面 id 不是官方食物编号，不作为官方编号使用",
        }

    dims = _dimensions(state_text)
    scientific = record.get("scientificName")
    return {
        "entryId": f"{source}:{code}",
        "source": source,
        "declared": {
            "officialCode": official_code,
            "officialCodeStatus": official_status,
            "officialCodeField": SOURCES[source]["idField"],
            "ndbNumber": record.get("ndbNumber"),
            "originalName": name,
            "aliases": aliases,
            "aliasStatus": alias_status,
            "englishName": record.get("nameEn"),
            "scientificName": scientific,
            "scientificNameStatus": "provided" if scientific else "not_provided",
            "productForm": _product_form(name),
            "processingState": {k: dims[k] for k in PROCESSING_DIMENSIONS},
            "handlingMarks": dims["配料"],
            "stateEvidence": state_evidence,
            "dataCategory": record.get("dataCategory"),
            "category": record.get("category"),
            "locator": record.get("locator"),
        },
    }


NOT_PRODUCED = (
    "跨来源数值比较结论",
    "哪一来源更准",
    "同食物合并补值",
    "营养高低排名",
    "学名/官方编号的推断填充",
)


def build_map() -> Dict:
    entries: List[Dict] = []
    for source in SOURCES:
        codes = SELECTION.get(source, [])
        records = load_source(source, codes)
        for code in codes:
            entries.append(declare_entry(source, code, records.get(code)))

    return {
        "schemaVersion": MAP_VERSION,
        "purpose": ("跨来源数值比较前的身份层证据：别名 / 学名 / 加工状态 / 官方编号。"
                    "本文件只做身份证据声明，不含任何营养数值。"),
        "generatedBy": "ai_service/scripts/cross_source_identity_audit.py --build",
        "selectionBasis": SELECTION_BASIS,
        "rules": {
            "sourceDerivedOnly": "字段值必须逐字来自来源自身字段；缺失记 not_provided，不推断、不翻译、不补全",
            "scientificNameNotGuessed": "学名只在来源提供时记录；TFDA/CN 无学名字段，一律 not_provided",
            "officialCodeNotGuessed": "CN 捕获页只有页面 id，记 not_provided；不把页面 id 当官方编号",
            "processingStateFromSourceText": "加工状态只从来源状态字段/名称标记提取，保留原文片段",
            "productFormIsNotProcessing": "产品形态（油/粉/汁/胚芽…）与加工状态（生熟/干鲜/保存状态）分开记",
            "noNumericComparison": "本文件不含营养数值，也不作为跨来源数值比较或合并补值的依据",
        },
        "sources": {
            source: {
                "datasetLabel": SOURCES[source]["datasetLabel"],
                "file": SOURCES[source]["file"],
                "idField": SOURCES[source]["idField"],
                "identityFields": SOURCES[source]["identityFields"],
            }
            for source in SOURCES
        },
        "entries": entries,
        "pairs": [
            {
                "pairId": pair["pairId"],
                "left": {"source": pair["left"][0], "code": pair["left"][1]},
                "right": {"source": pair["right"][0], "code": pair["right"][1]},
                "basis": pair["basis"],
            }
            for pair in PAIRS
        ],
        "notProduced": list(NOT_PRODUCED),
    }


# ---------------------------------------------------------------- 核验

def _check_not_provided_invariant(declared: Dict) -> List[str]:
    """not_provided 的字段必须为空 —— 防止手工填成"看似有证据"。"""
    problems: List[str] = []
    if declared.get("scientificNameStatus") == "not_provided" and declared.get("scientificName"):
        problems.append("学名标为 not_provided 但填了值（疑似猜测填充）")
    if declared.get("officialCodeStatus") == "not_provided" and declared.get("officialCode"):
        problems.append("官方编号标为 not_provided 但填了值（疑似猜测填充）")
    if declared.get("aliasStatus") == "not_provided" and declared.get("aliases"):
        problems.append("别名标为 not_provided 但填了值（疑似猜测填充）")
    return problems


def _compare(expected: Dict, actual: Dict) -> List[str]:
    diffs: List[str] = []
    for field in ("originalName", "englishName", "scientificName", "productForm",
                  "dataCategory", "category", "ndbNumber"):
        if expected.get(field) != actual.get(field):
            diffs.append(f"{field}: 声明={expected.get(field)!r} 来源={actual.get(field)!r}")
    if sorted(expected.get("aliases") or []) != sorted(actual.get("aliases") or []):
        diffs.append(f"aliases: 声明={expected.get('aliases')} 来源={actual.get('aliases')}")
    for key in PROCESSING_DIMENSIONS:
        if sorted(expected.get("processingState", {}).get(key) or []) != \
                sorted(actual.get("processingState", {}).get(key) or []):
            diffs.append(f"processingState.{key}: 声明={expected.get('processingState', {}).get(key)} "
                         f"来源={actual.get('processingState', {}).get(key)}")
    return diffs


def verify_entry(entry: Dict, records: Dict[str, Dict]) -> Dict:
    """声明 vs 来源原件。三态：verified / mismatch / unmatched。"""
    source = entry["source"]
    code = entry["entryId"].split(":", 1)[1]
    claim = entry.get("declared")
    record = records.get(code)

    if claim is None or record is None:
        return {
            "entryId": entry["entryId"],
            "source": source,
            "matchStatus": "unmatched",
            "matchLabel": MATCH_LABELS["unmatched"],
            "reason": f"本地来源文件中找不到编号 {code}；按规则不填充猜测值",
            "declared": claim,
            "sourceRecord": None,
        }

    actual_entry = declare_entry(source, code, record)
    actual = actual_entry["declared"]
    diffs = _compare(claim, actual)
    diffs += _check_not_provided_invariant(claim)

    return {
        "entryId": entry["entryId"],
        "source": source,
        "matchStatus": "mismatch" if diffs else "verified",
        "matchLabel": MATCH_LABELS["mismatch" if diffs else "verified"],
        "diffs": diffs,
        "declared": claim,
        "sourceRecord": actual,
    }


# ---------------------------------------------------------------- 闭环与配对

def _record_coverage(verified: List[Dict]) -> Dict[str, Dict]:
    def coverage(getter) -> Dict[str, object]:
        provided = sum(1 for item in verified if getter(item["sourceRecord"]))
        if provided == len(verified):
            status = "provided"
        elif provided == 0:
            status = "not_provided"
        else:
            status = "partial"
        return {"status": status, "provided": provided, "total": len(verified)}

    return {
        "官方编号": coverage(lambda d: d.get("officialCode")),
        "原始名": coverage(lambda d: d.get("originalName")),
        "别名": coverage(lambda d: d.get("aliases")),
        "官方英文名": coverage(lambda d: d.get("englishName")),
        "学名": coverage(lambda d: d.get("scientificName")),
        "加工状态": coverage(lambda d: any(d.get("processingState", {}).get(k)
                                          for k in PROCESSING_DIMENSIONS)),
    }


def audit_closure(source: str, results: List[Dict]) -> Dict:
    verified = [item for item in results if item["matchStatus"] == "verified"]
    unmatched = [item for item in results if item["matchStatus"] == "unmatched"]
    mismatched = [item for item in results if item["matchStatus"] == "mismatch"]
    coverage = _record_coverage(verified)
    field_form = FIELD_FORM[source]

    # 闭环口径：全部条目已核（声明 == 来源），且核心三项在**来源层有独立字段**。
    # 某条记录本身没填状态（如 國產紅棗 的樣品狀態只写「紅棗,綠皮帶紅」）记为记录级缺口，
    # 不算字段缺失，也不阻止闭环 —— 但必须在报告里列出来。
    core_ok = all(field_form.get(name) == "field" for name in CORE_DIMENSIONS)
    record_gaps = [
        f"{name}（{info['provided']}/{info['total']} 条有值）"
        for name, info in coverage.items()
        if info["status"] != "provided"
    ]
    return {
        "entries": len(results),
        "verified": len(verified),
        "unmatched": len(unmatched),
        "mismatch": len(mismatched),
        "closedLoop": bool(results) and not unmatched and not mismatched and core_ok,
        "fieldForm": field_form,
        "recordCoverage": coverage,
        "dimensionGaps": [f"{name}（{FIELD_FORM_LABELS[v]}）" for name, v in field_form.items()
                          if v == "not_provided"],
        "recordGaps": record_gaps,
        "closureRule": ("全部条目 verified，且 官方编号/原始名/加工状态 三项在来源层有独立字段；"
                        "条款级缺值记为记录级缺口，不阻止闭环但必须显式列出"),
    }


def _pair_food(entry: Dict) -> Dict:
    d = entry["declared"] or {}
    return {
        "source": entry["source"],
        "id": entry["entryId"].split(":", 1)[1],
        "name": d.get("originalName"),
        "nameEn": d.get("englishName"),
        "alias": "、".join(d.get("aliases") or []) or None,
        "description": d.get("stateEvidence", {}).get("raw"),
        "category": d.get("category"),
        "dataCategory": d.get("dataCategory"),
        "locator": d.get("locator"),
    }


def audit_pair(pair: Dict, audit_entries: Dict[str, Dict]) -> Dict:
    left = audit_entries.get(f"{pair['left']['source']}:{pair['left']['code']}")
    right = audit_entries.get(f"{pair['right']['source']}:{pair['right']['code']}")
    names = {
        "leftName": (left or {}).get("declared", {}).get("originalName") if left else None,
        "rightName": (right or {}).get("declared", {}).get("originalName") if right else None,
    }
    if not left or not right or not left.get("declared") or not right.get("declared"):
        return {**pair, **names, "identityReview": None,
                "identityConclusion": "未建立对应（条目未匹配，不能进入身份判定）",
                "sameFoodConfirmed": False,
                "quantitativeComparison": False, "blockers": ["条目缺失或未匹配"]}

    review = identity_review({
        "left": _pair_food(_entry_from_result(left)),
        "right": _pair_food(_entry_from_result(right)),
        "recallType": None,
    })
    counts = review["counts"]
    if counts["conflict"]:
        conclusion = "未建立对应（存在明确冲突）"
    elif counts["scope_mismatch"]:
        conclusion = "未建立对应（范围不一致，待确认）"
    elif counts["match"]:
        conclusion = "可能对应（仅部分字段一致，不足以确认）"
    else:
        conclusion = "未建立对应（信息不足）"

    return {
        **pair,
        **names,
        "identityConclusion": conclusion,
        "sameFoodConfirmed": False,
        "sourceState": {
            "left": _state_text((left.get("declared") or {}).get("processingState") or {}),
            "right": _state_text((right.get("declared") or {}).get("processingState") or {}),
            "note": ("条目表里的加工状态来自来源状态字段（如 TFDA 內容物描述）；"
                     "配对判定按 docs/170 的判定入口只读取名称与官方英文名，"
                     "两者口径不同，缺项说明可能不一致"),
        },
        "fields": review["fields"],
        "counts": counts,
        "recordType": review["recordType"],
        "processingState": review["processingState"],
        "nameEvidence": review["nameEvidence"],
        "blockers": review["blocking"],
        "quantitativeComparison": False,
        "note": "仅身份判定；即使字段全部一致也不产出跨来源数值比较",
    }


def _entry_from_result(result: Dict) -> Dict:
    return {"source": result["source"],
            "entryId": result["entryId"],
            "declared": result["declared"]}


# ---------------------------------------------------------------- 报告

def build_report(identity_map: Dict) -> Dict:
    records_by_source: Dict[str, Dict[str, Dict]] = {}
    for source in SOURCES:
        codes = [e["entryId"].split(":", 1)[1] for e in identity_map["entries"]
                 if e["source"] == source]
        records_by_source[source] = load_source(source, codes)

    results = [verify_entry(entry, records_by_source[entry["source"]])
               for entry in identity_map["entries"]]

    closure = {source: audit_closure(source, [r for r in results if r["source"] == source])
               for source in SOURCES}

    by_id = {item["entryId"]: item for item in results}
    pairs = [audit_pair(pair, by_id) for pair in identity_map.get("pairs", [])]

    sources_meta = {}
    for source, spec in SOURCES.items():
        files = [REPO_ROOT / p.strip() for p in spec["file"].split(",")]
        sources_meta[source] = {
            "datasetLabel": spec["datasetLabel"],
            "files": [{"file": (p.relative_to(REPO_ROOT).as_posix() if p.exists() else str(p)),
                       "sha256": sha256_file(p) if p.exists() else None,
                       "exists": p.exists()} for p in files],
        }

    status_counts = {key: sum(1 for r in results if r["matchStatus"] == key)
                     for key in MATCH_LABELS}
    closed = sorted(source for source, info in closure.items() if info["closedLoop"])
    return {
        "auditVersion": AUDIT_VERSION,
        "mapVersion": identity_map.get("schemaVersion"),
        "scope": SELECTION_BASIS,
        "sources": sources_meta,
        "summary": {
            "entries": len(results),
            "verified": status_counts["verified"],
            "unmatched": status_counts["unmatched"],
            "mismatch": status_counts["mismatch"],
            "closedLoopSources": closed,
            "closedLoopCount": len(closed),
            "pairs": len(pairs),
            "pairsWithSameFoodConfirmed": sum(1 for p in pairs if p.get("sameFoodConfirmed")),
            "quantitativeComparisons": 0,
        },
        "closure": closure,
        "entries": [
            {
                "entryId": r["entryId"],
                "source": r["source"],
                "matchStatus": r["matchStatus"],
                "matchLabel": r["matchLabel"],
                "reason": r.get("reason"),
                "diffs": r.get("diffs", []),
                "declared": r["declared"],
                "sourceRecord": r["sourceRecord"],
            }
            for r in results
        ],
        "pairs": pairs,
        "notProduced": list(NOT_PRODUCED),
        "conclusion": ("本报告只交付身份层证据：别名/学名/加工状态/官方编号的逐条核验与配对判定。"
                       "不产出跨来源数值比较结论，也不得出哪一来源更准。"),
    }


def _cell(text: Optional[str]) -> str:
    return (text if text not in (None, "") else "未提供").replace("|", "／")


def _state_cell(declared: Dict) -> str:
    if not declared:
        return "—"
    parts = []
    state = _state_text(declared.get("processingState") or {})
    parts.append(state)
    if declared.get("productForm"):
        parts.append("形态:" + "、".join(declared["productForm"]))
    if declared.get("handlingMarks"):
        parts.append("处理:" + "、".join(declared["handlingMarks"]))
    return " / ".join(parts)


def _official_name_cell(declared: Dict) -> str:
    if not declared:
        return "—"
    if declared.get("scientificName"):
        return "学名 " + declared["scientificName"]
    if declared.get("englishName"):
        return "官方英文名 " + declared["englishName"]
    return "未提供"


def render_markdown(report: Dict) -> str:
    lines: List[str] = []
    lines.append("# 跨来源身份证据核对表")
    lines.append("")
    lines.append(f"- 审计版本：`{report['auditVersion']}` · 声明版本：`{report['mapVersion']}`")
    lines.append(f"- 选样依据：{report['scope']}")
    lines.append("- 结论口径：只交付身份层证据；**不产出跨来源数值比较结论**")
    lines.append("")

    lines.append("## 1. 来源文件定版")
    lines.append("")
    lines.append("| 来源 | 数据集 | 文件 | sha256 |")
    lines.append("|---|---|---|---|")
    for source, meta in report["sources"].items():
        for item in meta["files"]:
            digest = (item["sha256"][:16] + "…") if item["sha256"] else "缺失"
            lines.append(f"| {source} | {meta['datasetLabel']} | `{item['file']}` | `{digest}` |")
    lines.append("")

    lines.append("## 2. 对照表")
    lines.append("")
    lines.append("| " + " | ".join(REQUIRED_COLUMNS) + " |")
    lines.append("|" + "---|" * len(REQUIRED_COLUMNS))
    for entry in report["entries"]:
        d = entry["declared"] or {}
        lines.append("| " + " | ".join([
            entry["source"],
            _cell(d.get("originalName")),
            _cell("；".join(d.get("aliases") or [])),
            _official_name_cell(d),
            _state_cell(d),
            _cell(d.get("officialCode")),
            entry["matchLabel"],
        ]) + " |")
    lines.append("")

    lines.append("## 3. 闭环核对")
    lines.append("")
    lines.append("| 来源 | 条目 | 已核 | 未匹配 | 证据不一致 | 核心三项字段形态 | 闭环 | 字段缺口 | 记录级缺口 |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for source, info in report["closure"].items():
        core_form = "、".join(
            f"{name}={FIELD_FORM_LABELS[info['fieldForm'][name]]}" for name in CORE_DIMENSIONS)
        lines.append(
            f"| {source} | {info['entries']} | {info['verified']} | {info['unmatched']} "
            f"| {info['mismatch']} | {core_form} | {'是' if info['closedLoop'] else '否'} "
            f"| {_cell('；'.join(info['dimensionGaps']))} "
            f"| {_cell('；'.join(info['recordGaps']))} |")
    lines.append("")

    lines.append("## 4. 配对身份判定（不产出数值比较）")
    lines.append("")
    lines.append("| 配对 | 左 | 右 | 判定 | 阻断项（前 3 条） |")
    lines.append("|---|---|---|---|---|")
    for pair in report["pairs"]:
        left = f"{pair['left']['source']}:{pair['left']['code']}（{pair.get('leftName') or '—'}）"
        right = f"{pair['right']['source']}:{pair['right']['code']}（{pair.get('rightName') or '—'}）"
        blockers = "；".join((pair.get("blockers") or [])[:3])
        lines.append(f"| {pair['pairId']} | {left} | {right} "
                     f"| {_cell(pair.get('identityConclusion'))} | {_cell(blockers)} |")
    lines.append("")
    lines.append("> 配对判定按 docs/170 的判定入口只读取**名称与官方英文名**；"
                 "条目表里的加工状态来自来源状态字段（如 TFDA 內容物描述），"
                 "未参与配对判定，两处缺项说明可能不同。")
    lines.append("")

    lines.append("## 5. 本报告不产出")
    lines.append("")
    for item in report["notProduced"]:
        lines.append(f"- {item}")
    lines.append("")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="跨来源身份层证据审计（WP-09）")
    parser.add_argument("--map", default=str(AI_ROOT / "config" / "source_identity_map.json"))
    parser.add_argument("--out", default=str(REPO_ROOT / "test_results" / "wp09-identity"))
    parser.add_argument("--audit-only", action="store_true", help="不重建声明，只核验现有 map")
    args = parser.parse_args(argv)

    map_path = Path(args.map)
    if not args.audit_only or not map_path.exists():
        identity_map = build_map()
        map_path.parent.mkdir(parents=True, exist_ok=True)
        map_path.write_text(json.dumps(identity_map, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
        print(f"已写入身份声明：{map_path}（{len(identity_map['entries'])} 条）")
    else:
        identity_map = json.loads(map_path.read_text(encoding="utf-8"))

    report = build_report(identity_map)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "identity-audit.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "identity-table.md").write_text(render_markdown(report), encoding="utf-8")

    summary = report["summary"]
    print(f"条目 {summary['entries']}：已核 {summary['verified']}、"
          f"未匹配 {summary['unmatched']}、证据不一致 {summary['mismatch']}")
    print(f"闭环来源：{', '.join(summary['closedLoopSources']) or '无'}")
    print(f"配对 {summary['pairs']}：同食物确认 {summary['pairsWithSameFoodConfirmed']}、"
          f"定量比较 {summary['quantitativeComparisons']}")
    print(f"已写入：{out / 'identity-audit.json'}、{out / 'identity-table.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
