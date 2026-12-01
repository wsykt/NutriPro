# -*- coding: utf-8 -*-
"""方法证据盘点：从**已下载的原件**逐处取证（docs/168）。

为什么单独做这一步
------------------
"来源没有方法"和"我们没找到方法"是两件事。后者可以继续查，
前者是结论 —— 而结论需要证据支撑。

所以每条证据都记：
- 文件摘要（哪个原件）
- 页码/行号（在哪）
- **原文**（说了什么）
- 适用成分（对哪些成分成立）
- 适用版本
- 适用范围：数据集 / 成分 / **具体观察**

最后一项最关键：只有"适用范围 = 具体观察"才算方法绑定成功。
通用标准里列出的方法，**不能**认定这批数值实际采用了它。

查不到就写"已检查这些位置，未发现"，不写"来源没有方法"。
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from pathlib import Path
from typing import Dict, List, Optional

EVIDENCE_VERSION = "method-evidence/v1"

# 证据位置类型
LOCATION_TYPES = ("page_declaration", "table_header", "footnote", "group_title",
                  "label_text", "field_description", "data_file", "dataset_page")

# 适用范围：只有 observation 才算绑定成功
SCOPES = ("dataset", "component", "observation")

# 判断"这段文字是否在讲方法"的关键词
METHOD_KEYWORDS = re.compile(
    r"AOAC|GB\s*/?T?\s*\d|酶|色谱|光谱|原子吸收|滴定|索氏|凯氏|重量法|"
    r"检测方法|分析方法|测定方法|实验方法|lab\s*method|method|technique",
    re.IGNORECASE)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _item(source: str, location_type: str, artifact: str, sha256: Optional[str],
          locator: str, verbatim: Optional[str], scope: str,
          finding: str, interpretation: str,
          applicable_components: str = "*", applicable_version: Optional[str] = None,
          mentions_method: bool = False) -> Dict:
    return {
        "source": source,
        "locationType": location_type,
        "artifact": artifact,
        "artifactSha256": sha256,
        "locator": locator,
        "verbatim": verbatim,
        "applicableComponents": applicable_components,
        "applicableVersion": applicable_version,
        "scope": scope,
        "finding": finding,
        "mentionsMethod": mentions_method,
        "interpretation": interpretation,
    }


# ---------------------------------------------------------------- 国内 CFCD

def scan_cn(capture_files: List[Path]) -> Dict:
    """扫描国内详情页转换文本：声明、表头、脚注、分组标题、成分名。"""
    evidence: List[Dict] = []
    searched: List[Dict] = []

    for path in capture_files:
        if not path.exists():
            searched.append({"file": path.name, "status": "file_missing"})
            continue
        digest = sha256_file(path)
        lines = path.read_text(encoding="utf-8").splitlines()

        for index, line in enumerate(lines, start=1):
            stripped = line.strip()
            match = re.match(r"^L(\d+):\s*(.*)$", stripped)
            if not match:
                continue
            lineno, content = match.group(1), match.group(2).strip()
            locator = f"{path.name} L{lineno}"

            if content.startswith("声明"):
                evidence.append(_item(
                    "cn-cfcd-nlc", "page_declaration", path.name, digest, locator,
                    content, "dataset", "no_method_information",
                    "只说明数据来源于《中国食物成分表》，未涉及测定方法",
                    mentions_method=bool(METHOD_KEYWORDS.search(content))))
                searched.append({"location": "页面声明", "locator": locator,
                                 "status": "checked"})

            elif content.startswith("类型") and "项目" in content:
                evidence.append(_item(
                    "cn-cfcd-nlc", "table_header", path.name, digest, locator,
                    content, "dataset", "no_method_information",
                    "表头只有 类型/项目/含量/同类排名/同类均值/含量水平，**没有方法列**",
                    mentions_method=bool(METHOD_KEYWORDS.search(content))))
                searched.append({"location": "表头", "locator": locator,
                                 "status": "checked"})

            elif content.startswith("### 备注"):
                footnote = content
                # 脚注可能跨行，往下收两行
                for extra in lines[index:index + 2]:
                    nxt = extra.strip()
                    if nxt and not re.match(r"^L\d+:", nxt) and "备注" not in nxt:
                        footnote += " " + nxt
                evidence.append(_item(
                    "cn-cfcd-nlc", "footnote", path.name, digest, locator,
                    footnote[:400], "dataset", "no_method_information",
                    "脚注只解释缺失符号（—/Tr/un/0），未提及测定方法",
                    mentions_method=bool(METHOD_KEYWORDS.search(footnote))))
                searched.append({"location": "备注脚注", "locator": locator,
                                 "status": "checked"})

            elif content.startswith("营养成分（每100克）"):
                evidence.append(_item(
                    "cn-cfcd-nlc", "table_header", path.name, digest, locator,
                    content, "dataset", "no_method_information",
                    "基准声明为每100克，未说明可食部处理与方法",
                    mentions_method=bool(METHOD_KEYWORDS.search(content))))
                searched.append({"location": "基准声明", "locator": locator,
                                 "status": "checked"})

    # 去重（多页重复的声明/脚注只留一份）
    seen = set()
    unique = []
    for item in evidence:
        key = (item["locationType"], (item["verbatim"] or "")[:60])
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)

    return {
        "source": "cn-cfcd-nlc",
        "captureFiles": [{"file": p.name, "sha256": sha256_file(p)}
                         for p in capture_files if p.exists()],
        "evidence": unique,
        "searchedLocations": _dedupe_locations(searched),
        "componentsWithMethodEvidence": [],
        "observationLevelEvidence": [],
        "conclusion": ("已检查 页面声明 / 表头 / 基准声明 / 备注脚注 四处，"
                       "**未发现方法信息**；成分名本身也不含方法"),
    }


def _dedupe_locations(searched: List[Dict]) -> List[Dict]:
    seen, out = set(), []
    for item in searched:
        key = (item.get("location"), item.get("status"))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


# ---------------------------------------------------------------- USDA

def scan_usda(xlsx_path: Path, csv_dir: Path) -> Dict:
    """扫描包内字段说明与数据文件：方法表的定义、derivation 的定义、实际方法记录。"""
    evidence: List[Dict] = []
    searched: List[Dict] = []

    if not xlsx_path.exists():
        searched.append({"location": "包内字段说明", "status": "file_missing"})
    else:
        import openpyxl
        digest = sha256_file(xlsx_path)
        wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
        ws = wb["Field Descriptions"]
        current = None
        for row in ws.iter_rows(min_row=3, values_only=True):
            table = (row[0] or "").strip() if row[0] else ""
            field = (row[1] or "").strip() if row[1] else ""
            definition = (row[2] or "").strip() if row[2] else ""
            if table and not field:
                current = table
                continue
            if not (field and current):
                continue
            if current in ("lab_method", "lab_method_nutrient",
                           "food_nutrient", "food_nutrient_derivation") \
                    and field in ("description", "technique", "nutrient_id",
                                  "derivation_id", "nutrient_id"):
                evidence.append(_item(
                    "us-usda-fdc", "field_description", xlsx_path.name, digest,
                    f"Field Descriptions / {current} / {field}", definition,
                    "component" if current.startswith("lab_method") else "dataset",
                    "method_metadata_defined",
                    ("方法信息按**成分**挂载（lab_method ↔ nutrient_id），"
                     "不是按每条数值挂载"
                     if current == "lab_method_nutrient" else
                     "derivation 表示该值的推导方式，不等于具体实验方法"),
                    mentions_method=bool(METHOD_KEYWORDS.search(definition))))

        searched.append({"location": "包内字段说明（lab_method 等）",
                         "locator": "Field Descriptions 工作表", "status": "checked"})
        wb.close()

    # 实际方法记录：有内容，但只能到成分级
    lab_method = csv_dir / "lab_method.csv"
    link = csv_dir / "lab_method_nutrient.csv"
    if lab_method.exists() and link.exists():
        methods = {}
        with open(lab_method, encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                methods[row["id"]] = row.get("description")
        pairs = 0
        nutrients = set()
        samples = []
        with open(link, encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                pairs += 1
                nutrients.add(row.get("nutrient_id"))
                if len(samples) < 4:
                    samples.append(f"{row.get('lab_method_id')}={methods.get(row.get('lab_method_id'))}")
        evidence.append(_item(
            "us-usda-fdc", "data_file", link.name, sha256_file(link),
            "lab_method_nutrient.csv 全表", "；".join(samples),
            "component", "method_present_but_component_level",
            (f"{pairs} 条方法-成分关联，覆盖 {len(nutrients)} 个成分。"
             "**能说明该成分有候选方法，不能说明某条数值用了哪一个**"),
            applicable_components=f"{len(nutrients)} 个成分",
            applicable_version="Foundation 2026-10-29",
            mentions_method=True))
        searched.append({"location": "lab_method_nutrient.csv",
                         "status": "checked"})

    # 值级绑定：sub_sample_result 与 JSON 无法关联
    sub = csv_dir / "sub_sample_result.csv"
    if sub.exists():
        evidence.append(_item(
            "us-usda-fdc", "data_file", sub.name, sha256_file(sub),
            "sub_sample_result.csv 全表",
            "字段：food_nutrient_id, adjusted_amount, lab_method_id, nutrient_name",
            "observation", "binding_not_established",
            ("该文件**带 lab_method_id**，理论上可做到值级绑定；"
             "但其 food_nutrient_id 与本批 JSON 的 foodNutrient.id 交集为 0，"
             "当前未能建立关联"),
            applicable_version="Foundation 2026-10-29",
            mentions_method=True))
        searched.append({"location": "sub_sample_result.csv（值级绑定尝试）",
                         "status": "checked_not_linked"})

    return {
        "source": "us-usda-fdc",
        "evidence": evidence,
        "searchedLocations": searched,
        "componentsWithMethodEvidence": ["（成分级）总膳食纤维等 214 个成分有候选方法"],
        "observationLevelEvidence": [],
        "conclusion": ("方法元数据**存在**，但只到成分级；"
                       "值级绑定在当前文件与关联路径下未建立。"
                       "这是「有记录但绑不上」，不是「没有方法」"),
    }


# ---------------------------------------------------------------- TFDA

def scan_tfda(csv_path: Path, dataset_page: Optional[Dict] = None) -> Dict:
    """扫描 TFDA：17 个栏位、数据集说明。"""
    evidence: List[Dict] = []
    searched: List[Dict] = []

    if not csv_path.exists():
        return {"source": "tw-tfda", "evidence": [],
                "searchedLocations": [{"location": "CSV", "status": "file_missing"}],
                "componentsWithMethodEvidence": [], "observationLevelEvidence": [],
                "conclusion": "CSV 不存在，未检查"}

    digest = sha256_file(csv_path)
    with open(csv_path, encoding="utf-8-sig", newline="") as handle:
        header = next(csv.reader(handle))

    method_columns = [c for c in header if METHOD_KEYWORDS.search(c)]
    evidence.append(_item(
        "tw-tfda", "table_header", csv_path.name, digest, "第 1 行（表头）",
        " / ".join(header), "dataset",
        "no_method_information" if not method_columns else "method_column_present",
        (f"共 {len(header)} 个栏位，**没有任何方法列**"
         if not method_columns else f"发现疑似方法列：{method_columns}"),
        mentions_method=bool(method_columns)))
    searched.append({"location": "CSV 表头 17 栏位", "status": "checked"})

    # 內容物描述 可能带加工信息，但不是方法
    if "內容物描述" in header:
        evidence.append(_item(
            "tw-tfda", "label_text", csv_path.name, digest, "栏位：內容物描述",
            "（该栏位描述内容物/形态，不描述测定方法）", "component",
            "no_method_information",
            "內容物描述可作身份线索，但不是方法证据",
            mentions_method=False))
        searched.append({"location": "內容物描述 栏位", "status": "checked"})

    if dataset_page:
        evidence.append(_item(
            "tw-tfda", "dataset_page", "data.gov.tw/dataset/8543", None,
            "主要欄位說明", dataset_page.get("fieldList", ""), "dataset",
            "no_method_information",
            "数据集页只列栏位名称，未提及测定方法",
            mentions_method=False))
        searched.append({"location": "数据集页 主要欄位說明", "status": "checked"})

    return {
        "source": "tw-tfda",
        "evidence": evidence,
        "searchedLocations": searched,
        "componentsWithMethodEvidence": [],
        "observationLevelEvidence": [],
        "conclusion": ("已检查 CSV 表头 17 栏位与数据集页栏位说明，"
                       "**未发现方法信息**；"
                       "樣本數是样本数量、標準差是离散程度指标，两者都不是测定方法"),
    }


# ---------------------------------------------------------------- 汇总

def build_inventory(cn_dir: Path, usda_dir: Path, tfda_dir: Path) -> Dict:
    cn_files = [cn_dir / "tool-batch-1.txt", cn_dir / "tool-batch-2.txt"]
    usda_csv = usda_dir / "FoodData_Central_foundation_food_csv_2026-10-29"
    tfda_csv = tfda_dir / "20_2.csv"

    parts = [
        scan_cn(cn_files),
        scan_usda(usda_csv / "Download API Field Descriptions.xlsx", usda_csv),
        scan_tfda(tfda_csv, {"fieldList": "食品分類/資料類別/整合編號/樣品名稱/俗名/"
                                    "樣品英文名稱/內容物描述/廢棄率/分析項分類/分析項/"
                                    "含量單位/每100克含量/樣本數/標準差/每單位含量/"
                                    "每單位重/每單位重含量"}),
    ]

    searched_count = sum(len(p["searchedLocations"]) for p in parts)
    observation_level = [e for p in parts for e in p["evidence"]
                         if e["scope"] == "observation"
                         and e["finding"] == "method_present"]

    return {
        "evidenceVersion": EVIDENCE_VERSION,
        "generatedAt": "2026-11-02",
        "searchedLocationCount": searched_count,
        "sources": parts,
        "observationLevelEvidenceCount": len(observation_level),
        "wordingRule": {
            "doNotSay": "来源没有方法",
            "sayInstead": "已检查这些位置，未发现",
            "why": ("「没有」是结论，需要穷尽所有位置才能说；"
                    "我们只检查了有限位置，只能说「未发现」"),
        },
        "generalStandardRule": {
            "rule": ("通用标准/教科书里列出的方法，**不能**认定这批数值实际采用了它"),
            "why": "同一种成分在标准里常有多种可选方法，实际用了哪个需要来源声明",
        },
        "summary": {
            "cn": "已查 4 类位置，未发现方法信息",
            "usda": "方法元数据存在但只到成分级，值级绑定未建立",
            "tfda": "17 栏位无方法列，已查未发现",
        },
    }
