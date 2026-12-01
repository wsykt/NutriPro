# -*- coding: utf-8 -*-
"""S2.0 来源字段字典：USDA 与 TFDA（docs/164）。

只做**字段字典与版本清单**，不下载数据、不写 staging、不映射具体数值。

每条字段都带 `origin`（依据哪份文档）与 `evidenceUrl`。
没有依据的字段不写进来 —— 宁可少一个字段，也不要凭印象补。

两个来源的结构差异（直接影响适配器怎么写）
------------------------------------------
| | 中国 CFCD（已接入） | USDA FDC | TFDA |
|---|---|---|---|
| 形态 | **宽表**：一行食物、一列一个成分 | **长表**：food / food_nutrient 分表 | **长表**：一行一个「分析項」 |
| 成分标识 | 列名（中文+英文） | `nutrient_id` + `nutrient.name` | `分析項` 文本 |
| 基准 | 页面标「每100克」 | `amount` 定义为**每 100g** | `每100克含量` |
| 可食部 | 单列「食部 %」 | 无该列；`food_portion` / `is_refuse` 另表 | `廢棄率`（废弃率，不是食部） |
| 方法 | **无** | `lab_method`（按成分挂）+ `derivation_id`（按值挂） | **无** |
| 样本量 | 无 | `data_points` | `樣本數` |
| 离散度 | 无 | `standard_error` / `min` / `max` / `median` | `標準差` |

**`lab_method` 是按成分挂的，不是按值挂的** —— 有 lab_method 不等于"这条数值是测出来的"，
还要看 `food_nutrient.derivation_id` 是不是 analytical。
这一点决定了"USDA 方法已知"是个**逐条判断**，不是整体属性。
"""

from __future__ import annotations

from typing import Dict, List

DICTIONARY_VERSION = "source-dictionary/v2"

# ---------------------------------------------------------------- 依据文档

EVIDENCE = {
    "usda_field_pdf": {
        "title": "FoodData Central Download Field Descriptions",
        "url": "https://fdc.nal.usda.gov/docs/Download_Field_Descriptions_Oct2020.pdf",
        "retrievedAt": "2026-11-02",
        "kind": "official_field_description",
        "sha256": None,
        "note": "文档版本标注 Oct2020；页面未提供更新的字段说明",
    },
    "usda_download_page": {
        "title": "FoodData Central Download Datasets",
        "url": "https://fdc.nal.usda.gov/download-datasets/",
        "retrievedAt": "2026-11-02",
        "kind": "official_dataset_listing",
        "sha256": None,
    },
    "usda_licence": {
        "title": "FoodData Central API Guide — 许可段落",
        "url": "https://fdc.nal.usda.gov/api-guide/",
        "retrievedAt": "2026-11-02",
        "kind": "official_licence",
        "sha256": None,
        "note": "原文指「USDA FoodData Central data」，非仅 API 响应；下载页本身未载条款",
    },
    "tfda_dataset_page": {
        "title": "政府資料開放平臺 — 食品營養成分資料集",
        "url": "https://data.gov.tw/dataset/8543",
        "retrievedAt": "2026-11-02",
        "kind": "official_dataset_page",
        "sha256": None,
        "note": "詮釋資料更新時間 2026-10-05；更新頻率 每3月",
    },
}

# ---------------------------------------------------------------- 数据集清单

USDA_DATASETS = {
    "foundation": {
        "dataType": "Foundation",
        "label": "Foundation Foods",
        "release": "10/2026",
        "publishedAt": "2026-10-29",
        "updating": True,
        "formats": ["CSV", "JSON"],
        "approxSize": {"csvZip": "4.1M", "csvUnzipped": "35M"},
        "whyThisFirst": ("S2.1 首选：成分有实验室方法元数据，且 data_type 单一，"
                         "不会与其他数据类型混用"),
    },
    "sr_legacy": {
        "dataType": "SR Legacy",
        "label": "SR Legacy",
        "release": "04/2018",
        "publishedAt": "2018-04",
        "updating": False,
        "formats": ["CSV", "JSON"],
        "approxSize": {"csvZip": "6.7M", "csvUnzipped": "54M"},
        "whyNotFirst": ("官方原文：These data will not be updated —— 冻结版。"
                        "年代旧不自动等于不适用，但不宜作首批"),
    },
    "fndds": {
        "dataType": "FNDDS",
        "label": "Food and Nutrient Database for Dietary Studies",
        "release": "2021-2023（10/2024）",
        "publishedAt": "2024-10-31",
        "updating": True,
        "formats": ["CSV", "JSON"],
        "approxSize": {"csvZip": "200M", "csvUnzipped": "1.6G"},
        "whyNotFirst": "体量大且以膳食调查份量为主，与本轮'每100g 成分'目标不同",
    },
    "branded": {
        "dataType": "Branded",
        "label": "Branded Foods",
        "release": "10/2026",
        "publishedAt": "2026-10-29",
        "updating": True,
        "formats": ["CSV", "JSON"],
        "approxSize": {"csvZip": "432M", "csvUnzipped": "3G"},
        "whyNotFirst": "标签数据，不是实验测定；与成分表口径不同，应单独一库",
    },
}

# `data_type` 列的取值：适配器必须按它分流，不能把 Branded 混进 Foundation
USDA_DATA_TYPE_VALUES = ("Foundation", "SR Legacy", "Survey (FNDDS)", "Branded")

# ---------------------------------------------------------------- USDA 字段

# 只列 S2.1 需要的表；字段与定义取自官方字段说明 PDF。
USDA_TABLES: Dict[str, Dict] = {
    "food": {
        "file": "food.csv",
        "purpose": "食物主表",
        "fields": {
            "fdc_id": {"def": "食物的唯一永久标识", "origin": "usda_field_pdf"},
            "data_type": {"def": "食物数据类型（Foundation / SR Legacy / Survey (FNDDS) / Branded）",
                          "origin": "usda_field_pdf"},
            "description": {"def": "食物描述", "origin": "usda_field_pdf"},
            "food_category_id": {"def": "所属食物类别的 id", "origin": "usda_field_pdf"},
            "publication_date": {"def": "该食物发布到 FDC 的日期", "origin": "usda_field_pdf"},
            "scientific_name": {"def": "学名", "origin": "usda_field_pdf"},
        },
    },
    "food_nutrient": {
        "file": "food_nutrient.csv",
        "purpose": "成分观察（长表）",
        "fields": {
            "id": {"def": "该行唯一标识", "origin": "usda_field_pdf"},
            "fdc_id": {"def": "所属食物", "origin": "usda_field_pdf"},
            "nutrient_id": {"def": "所属成分", "origin": "usda_field_pdf"},
            "amount": {"def": "每 100g 食物中该成分的量；单位见 nutrient 表",
                       "origin": "usda_field_pdf",
                       "note": "**基准是每100g**，但可食部处理方式与我们不同"},
            "data_points": {"def": "该值基于的观测数", "origin": "usda_field_pdf"},
            "derivation_id": {"def": "该值的推导方式 id（A=analytical 等）",
                              "origin": "usda_field_pdf",
                              "note": "**决定这条值是不是测出来的**，与 lab_method 不是一回事"},
            "standard_error": {"def": "标准误", "origin": "usda_field_pdf"},
            "min": {"def": "最小值", "origin": "usda_field_pdf"},
            "max": {"def": "最大值", "origin": "usda_field_pdf"},
            "median": {"def": "中位数", "origin": "usda_field_pdf"},
            "footnote": {"def": "对该值的异常说明", "origin": "usda_field_pdf",
                         "note": "上下文证据渠道之一"},
            "min_year_acquired": {"def": "所用样品的最早采购年份", "origin": "usda_field_pdf"},
        },
    },
    "nutrient": {
        "file": "nutrient.csv",
        "purpose": "成分字典",
        "fields": {
            "id": {"def": "成分 id", "origin": "usda_field_pdf"},
            "name": {"def": "成分名称", "origin": "usda_field_pdf"},
            "unit_name": {"def": "该成分的标准单位（按每100g）", "origin": "usda_field_pdf"},
            "nutrient_nbr": {"def": "成分编号（唯一代码）", "origin": "usda_field_pdf"},
        },
    },
    "food_nutrient_derivation": {
        "file": "food_nutrient_derivation.csv",
        "purpose": "推导方式字典",
        "fields": {
            "id": {"def": "推导方式 id", "origin": "usda_field_pdf"},
            "code": {"def": "代码，如 A 表示 analytical", "origin": "usda_field_pdf"},
            "description": {"def": "推导方式说明", "origin": "usda_field_pdf"},
        },
    },
    "food_nutrient_source": {
        "file": "food_nutrient_source.csv",
        "purpose": "数值来源字典",
        "fields": {
            "id": {"def": "来源 id", "origin": "usda_field_pdf"},
            "code": {"def": "代码，如 4 表示 calculated or imputed", "origin": "usda_field_pdf"},
            "description": {"def": "来源说明", "origin": "usda_field_pdf"},
        },
    },
    "lab_method": {
        "file": "lab_method.csv",
        "purpose": "实验室方法（**按成分挂，不按值挂**）",
        "fields": {
            "id": {"def": "方法 id", "origin": "usda_field_pdf"},
            "description": {"def": "实验室方法描述", "origin": "usda_field_pdf"},
            "technique": {"def": "总体技术", "origin": "usda_field_pdf"},
            "link": {"def": "方法详情链接", "origin": "usda_field_pdf"},
        },
        "caveat": ("lab_method 通过 lab_method_nutrient 与 nutrient_id 关联，"
                   "是**按成分**挂的。有方法记录不代表某条 food_nutrient 就是用该方法测的；"
                   "还要看 derivation_id 是否为 analytical。"),
    },
    "lab_method_nutrient": {
        "file": "lab_method_nutrient.csv",
        "purpose": "方法↔成分关联",
        "fields": {
            "id": {"def": "行标识", "origin": "usda_field_pdf"},
            "lab_method_id": {"def": "方法 id", "origin": "usda_field_pdf"},
            "nutrient_id": {"def": "该方法能测的成分", "origin": "usda_field_pdf"},
        },
    },
    "food_portion": {
        "file": "food_portion.csv",
        "purpose": "份量（含废弃部分处理）",
        "fields": {
            "id": {"def": "行标识", "origin": "usda_field_pdf"},
            "fdc_id": {"def": "所属食物", "origin": "usda_field_pdf"},
            "seq_num": {"def": "显示顺序", "origin": "usda_field_pdf"},
            "amount": {"def": "份量数值", "origin": "usda_field_pdf"},
            "measure_unit_id": {"def": "计量单位", "origin": "usda_field_pdf"},
            "portion_description": {"def": "份量描述", "origin": "usda_field_pdf"},
            "modifier": {"def": "形态限定词（melted/crushed/diced 等）", "origin": "usda_field_pdf"},
            "gram_weight": {"def": "该份量的克重", "origin": "usda_field_pdf"},
        },
    },
    "food_component": {
        "file": "food_component.csv",
        "purpose": "食物组成（含 refuse 判定）",
        "fields": {
            "id": {"def": "行标识", "origin": "usda_field_pdf"},
            "fdc_id": {"def": "所属食物", "origin": "usda_field_pdf"},
            "name": {"def": "组成名称，如 bone", "origin": "usda_field_pdf"},
            "pct_weight": {"def": "占总重百分比", "origin": "usda_field_pdf"},
            "is_refuse": {"def": "是否为不可食部分（refuse）", "origin": "usda_field_pdf"},
            "gram_weight": {"def": "该组成的克重", "origin": "usda_field_pdf"},
        },
        "caveat": ("USDA 没有与「食部%」一一对应的列。可食性要从 food_component.is_refuse "
                   "与 food_portion 推断，**不能直接等同于我们的食部字段**。"),
    },
    "food_category": {
        "file": "food_category.csv",
        "purpose": "食物类别字典",
        "fields": {
            "id": {"def": "类别 id", "origin": "usda_field_pdf"},
            "code": {"def": "类别代码", "origin": "usda_field_pdf"},
            "description": {"def": "类别描述", "origin": "usda_field_pdf"},
        },
    },
}

# ---------------------------------------------------------------- TFDA 字段

# 18 个栏位，顺序与官方「主要欄位說明」一致。
TFDA_FIELDS: Dict[str, Dict] = {
    "食品分類": {"def": "食物类别", "origin": "tfda_dataset_page"},
    "資料類別": {"def": "资料类别", "origin": "tfda_dataset_page"},
    "整合編號": {"def": "整合编号（食物标识）", "origin": "tfda_dataset_page",
                 "note": "**是来源食物 ID，不是本地 foodId**"},
    "樣品名稱": {"def": "样品名称", "origin": "tfda_dataset_page"},
    "俗名": {"def": "俗名", "origin": "tfda_dataset_page"},
    "樣品英文名稱": {"def": "样品英文名", "origin": "tfda_dataset_page"},
    "內容物描述": {"def": "内容物描述", "origin": "tfda_dataset_page",
                   "note": "加工/形态线索，可作为身份证据"},
    "廢棄率": {"def": "废弃率", "origin": "tfda_dataset_page",
               "note": "**是废弃率，不是食部**；食部≈100−废弃率，但不能直接当已核"},
    "分析項分類": {"def": "分析项分类（成分分组）", "origin": "tfda_dataset_page"},
    "分析項": {"def": "分析项名称（成分名）", "origin": "tfda_dataset_page",
               "note": "**长表的关键列**：一行一个成分"},
    "含量單位": {"def": "含量单位", "origin": "tfda_dataset_page"},
    "每100克含量": {"def": "每 100 克含量", "origin": "tfda_dataset_page",
                    "note": "基准与我们的「每100克」同形，但可食部处理需核对"},
    "樣本數": {"def": "样本数", "origin": "tfda_dataset_page"},
    "標準差": {"def": "标准差", "origin": "tfda_dataset_page"},
    "每單位含量": {"def": "每单位含量", "origin": "tfda_dataset_page",
                   "note": "**不是每100g**，不能与「每100克含量」混用"},
    "每單位重": {"def": "每单位重", "origin": "tfda_dataset_page"},
    "每單位重含量": {"def": "每单位重含量", "origin": "tfda_dataset_page"},
}

TFDA_DATASET = {
    "datasetId": "tw-tfda",
    "label": "食品營養成分資料集",
    "publisher": "衛生福利部食品藥物管理署",
    "landingPage": "https://data.gov.tw/dataset/8543",
    "metadataUpdatedAt": "2026-10-05",
    "firstPublished": "2016-01-01",
    "updateFrequency": "每3月",
    "formats": ["CSV", "JSON", "XML"],
    "downloadUrls": {
        "csv": "https://data.fda.gov.tw/data/opendata/export/20/csv",
        "json": "https://data.fda.gov.tw/data/opendata/export/20/json",
        "xml": "https://data.fda.gov.tw/data/opendata/export/20/xml",
    },
    "licence": "政府資料開放授權條款-第1版",
    "cost": "免費",
    "compression": "資料量大，以 ZIP 壓縮",
    "versionNote": ("**没有语义化版本号**，只有詮釋資料更新時間与「每3月」更新频率；"
                    "适配器必须按下载时点的文件 hash 定版本，不能靠日期"),
    "structureNote": ("长表：一行 = 一个食物的一个「分析項」。"
                      "同一食物会有多行，需按整合編號聚合，"
                      "**不能把「每單位含量」当成「每100克含量」**"),
}

# ---------------------------------------------------------------- 方法可得性

METHOD_AVAILABILITY = {
    "cn-cfcd-nlc": {
        "assayMethod": None,
        "derivationType": None,
        "available": False,
        "note": "页面只给数值，无方法、无推导方式",
    },
    "us-usda-fdc": {
        "assayMethod": "conditional",
        "derivationType": "per_value",
        "available": "conditional",
        "note": ("lab_method 按成分挂（lab_method_nutrient），"
                 "derivation_id 按值挂。只有 derivation_id 为 analytical **且** "
                 "该成分有 lab_method 时，才谈得上「方法已知」；"
                 "**不是整个数据集的属性，必须逐条读**"),
    },
    "tw-tfda": {
        "assayMethod": None,
        "derivationType": None,
        "available": False,
        "note": "18 个栏位里没有方法列；有樣本數与標準差，但不等于方法",
    },
}


def method_evidence_for(dataset_id: str, derivation_code: str = None,
                        has_lab_method: bool = False,
                        method_name: str = None,
                        method_evidence: str = None) -> Dict:
    """给方法可比性用的证据快照。

    两个必须分清的层次
    ------------------
    1. **`derivation_id` 不是字母 `A`**，它是外键，要关联
       `food_nutrient_derivation.id` 才能读到 `code`。本函数收的是**已解析的 code**
       （`A` / `AS` / `NC` …），解析是适配器的责任。
    2. **`code=A` 只表示"分析获得"，不等于已确定具体实验方法**。
       成分存在 `lab_method` 记录，也不证明某条观察采用了该方法。

    因此默认返回 `method=None`（方法名未知）：
    - 只有 `code=A` 且该成分有 `lab_method` 时，`recordPresent=True`
    - 只有调用方**确实读到了方法名并给出证据**（`method_name` + `method_evidence`），
      才填 `method`

    没有证据时**禁止**填方法名；原件确实提供时**允许**保存 —— 不搞永久黑名单。
    """
    availability = METHOD_AVAILABILITY.get(dataset_id, {})
    if dataset_id != "us-usda-fdc":
        return {"method": None, "evidence": None, "recordPresent": False,
                "note": availability.get("note", "该来源不提供方法信息")}

    code = (derivation_code or "").strip().upper()
    is_analytical = code == "A"

    if not (is_analytical and has_lab_method):
        return {"method": None, "evidence": None, "recordPresent": False,
                "derivationCode": code or None,
                "note": ("derivation code 非 A，或无 lab_method —— "
                         "方法未知，不能据此判'方法不同'")}

    if method_name and method_evidence:
        # 原件确实给出了方法名与定位 → 允许保存
        return {"method": method_name, "evidence": method_evidence,
                "recordPresent": True, "derivationCode": code,
                "note": "方法名与证据齐备（来自原件，不是预设）"}

    return {"method": None, "recordPresent": True, "derivationCode": code,
            "evidence": "lab_method（具体方法名需按 nutrient_id 读取）",
            "note": ("存在方法记录，但方法名尚未取得 —— "
                     "不能预设为某个 AOAC 编号，也不能据此判'方法相同'或'不同'")}


# ---------------------------------------------------------------- 字段 → 概念候选

# 只给"候选"，不给结论 —— 真正的映射要等 S2.1 拿到样本再定。
FIELD_TO_CONCEPT_CANDIDATES: Dict[str, Dict[str, List[str]]] = {
    "us-usda-fdc": {
        "Energy": ["energy"],
        "Protein": ["protein_total"],
        "Total lipid (fat)": ["fat_total"],
        "Carbohydrate, by difference": ["carbohydrate_by_difference"],
        "Carbohydrate, by summation": ["carbohydrate_available"],
        "Fiber, total dietary": ["dietary_fiber_total"],
        "Fiber, soluble": ["dietary_fiber_soluble"],
        "Fiber, insoluble": ["dietary_fiber_insoluble"],
        "Calcium, Ca": ["calcium"],
        "Iron, Fe": ["iron"],
        "Vitamin A, RAE": ["vitamin_a_rae"],
        "Vitamin A, IU": [],
        "Vitamin E (alpha-tocopherol)": ["vitamin_e_alpha_te"],
        "Fatty acids, total saturated": ["fatty_acid_sfa"],
        "Fatty acids, total monounsaturated": ["fatty_acid_mufa"],
        "Fatty acids, total polyunsaturated": ["fatty_acid_pufa"],
    },
    "tw-tfda": {
        "熱量": ["energy"],
        "水分": ["water"],
        "粗蛋白": ["protein_total"],
        "粗脂肪": ["fat_total"],
        "碳水化合物": ["carbohydrate_by_difference", "carbohydrate_available"],
        "膳食纖維": ["dietary_fiber_total"],
        "灰分": ["ash"],
        "鈉": ["sodium"],
        "鈣": ["calcium"],
        "鐵": ["iron"],
    },
}


def validate() -> List[Dict]:
    """字典自身的完整性：每个字段都要有依据，每个依据都要能追到 URL。"""
    problems: List[Dict] = []

    for table, spec in USDA_TABLES.items():
        if not spec.get("file", "").endswith(".csv"):
            problems.append({"code": "E_FILE_NAME", "table": table,
                             "detail": f"文件名可疑: {spec.get('file')}"})
        for field, meta in spec["fields"].items():
            if not meta.get("def"):
                problems.append({"code": "E_FIELD_NO_DEF", "table": table,
                                 "field": field, "detail": "缺定义"})
            origin = meta.get("origin")
            if origin not in EVIDENCE:
                problems.append({"code": "E_FIELD_NO_ORIGIN", "table": table,
                                 "field": field, "detail": f"依据未知: {origin}"})

    for field, meta in TFDA_FIELDS.items():
        if not meta.get("def"):
            problems.append({"code": "E_FIELD_NO_DEF", "table": "tfda",
                             "field": field, "detail": "缺定义"})
        if meta.get("origin") not in EVIDENCE:
            problems.append({"code": "E_FIELD_NO_ORIGIN", "table": "tfda",
                             "field": field, "detail": f"依据未知: {meta.get('origin')}"})

    for key, ev in EVIDENCE.items():
        if not ev.get("url"):
            problems.append({"code": "E_EVIDENCE_NO_URL", "evidence": key,
                             "detail": "依据缺 URL"})
        if ev.get("sha256") is None:
            # 不是错误，但要显式提示：原件摘要未取
            problems.append({"code": "W_EVIDENCE_NO_HASH", "evidence": key,
                             "detail": "原件摘要未取（未下载原始文件）", "warning": True})

    for dataset_id, table in FIELD_TO_CONCEPT_CANDIDATES.items():
        for name, concepts in table.items():
            if not isinstance(concepts, list):
                problems.append({"code": "E_CANDIDATE_TYPE", "dataset": dataset_id,
                                 "field": name, "detail": "候选必须是列表"})

    return problems


def errors_only(problems: List[Dict]) -> List[Dict]:
    return [p for p in problems if not p.get("warning")]


def inventory() -> Dict:
    """来源清单：版本、文件、授权、原件摘要状态。"""
    return {
        "dictionaryVersion": DICTIONARY_VERSION,
        "generatedAt": "2026-11-02",
        "noDataDownloaded": True,
        "sources": {
            "us-usda-fdc": {
                "publisher": "USDA",
                "region": "US",
                "landingPage": "https://fdc.nal.usda.gov/download-datasets/",
                "licence": EVIDENCE["usda_licence"]["title"],
                "licenceUrl": EVIDENCE["usda_licence"]["url"],
                "licenceScope": "USDA FoodData Central data（非仅 API 响应）",
                "datasets": USDA_DATASETS,
                "dataTypeColumn": "food.data_type",
                "dataTypeValues": list(USDA_DATA_TYPE_VALUES),
                "files": {t: {"file": s["file"], "purpose": s["purpose"]}
                          for t, s in USDA_TABLES.items()},
                "fileHashStatus": "not_downloaded",
                "methodAvailability": METHOD_AVAILABILITY["us-usda-fdc"],
            },
            "tw-tfda": {
                "publisher": TFDA_DATASET["publisher"],
                "region": "TW",
                "landingPage": TFDA_DATASET["landingPage"],
                "licence": TFDA_DATASET["licence"],
                "metadataUpdatedAt": TFDA_DATASET["metadataUpdatedAt"],
                "updateFrequency": TFDA_DATASET["updateFrequency"],
                "formats": TFDA_DATASET["formats"],
                "downloadUrls": TFDA_DATASET["downloadUrls"],
                "versionNote": TFDA_DATASET["versionNote"],
                "structureNote": TFDA_DATASET["structureNote"],
                "fileHashStatus": "not_downloaded",
                "methodAvailability": METHOD_AVAILABILITY["tw-tfda"],
            },
            "cn-cfcd-nlc": {
                "publisher": "中国疾控中心营养与健康所",
                "region": "CN",
                "licence": "页面声明未经允许不得用于商业目的",
                "alreadyIngested": True,
                "methodAvailability": METHOD_AVAILABILITY["cn-cfcd-nlc"],
            },
        },
    }


# ---------------------------------------------------------------- 实际包结构（2026-10）

# 上面 USDA_TABLES 来自官方 Oct2020 字段说明；**实际下载包的结构与之不同**。
# 这一段记录实际观察到的包内结构，差异由 `structure_diff()` 逐项列出。

FOUNDATION_CSV_2026_10 = {
    "release": "2026-10-29",
    "zipName": "FoodData_Central_foundation_food_csv_2026-10-29.zip",
    "url": "https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_foundation_food_csv_2026-10-29.zip",
    "declaredSizeOnPage": {"zip": "4.1M", "unzipped": "35M"},
    "actualSize": {"zipBytes": 1127612, "unzippedBytes": 7033820},
    "sizeMismatch": True,
    "files": {
        "foundation_food.csv": ["fdc_id", "NDB_number", "footnote"],
        "sub_sample_result.csv": ["food_nutrient_id", "adjusted_amount",
                                  "lab_method_id", "nutrient_name"],
        "nutrient.csv": ["id", "name", "unit_name", "nutrient_nbr", "rank"],
        "lab_method.csv": ["id", "description", "technique"],
        "lab_method_code.csv": ["lab_method_id", "code"],
        "lab_method_nutrient.csv": ["lab_method_id", "nutrient_id"],
        "food_category.csv": ["id", "code", "description"],
        "measure_unit.csv": ["id", "name"],
        "food_attribute_type.csv": ["id", "name", "description"],
        "food_protein_conversion_factor.csv": ["food_nutrient_conversion_factor_id", "value"],
        "agricultural_samples.csv": ["fdc_id", "acquisition_date", "market_class",
                                     "treatment", "state"],
        "acquisition_samples.csv": ["fdc_id_of_sample_food", "fdc_id_of_acquisition_food"],
        "market_acquisition.csv": ["fdc_id", "brand_description", "expiration_date",
                                   "label_weight", "location", "acquisition_date",
                                   "sales_type", "sample_lot_nbr", "sell_by_date",
                                   "store_city", "store_name", "store_state",
                                   "upc_code", "acquisition_number"],
    },
    "innerDoc": "Download API Field Descriptions.xlsx",
    "structuralGaps": [
        "**没有 food.csv**：本包拿不到食物名称、data_type、food_category_id",
        "**没有 food_nutrient.csv**：sub_sample_result.food_nutrient_id 在包内无法解析到 fdc_id",
        "**没有 food_nutrient_derivation.csv / food_nutrient_source.csv**："
        "derivation 只能从 JSON 或全局字典取得",
        "没有 food_portion.csv / food_component.csv：无法判断 refuse / 可食部",
        "**因此 CSV 包本身不足以构建「食物 → 成分观察」**，需要同版本 JSON 配合",
    ],
}

FOUNDATION_JSON_2026_10 = {
    "release": "2026-10-29",
    "zipName": "FoodData_Central_foundation_food_json_2026-10-29.zip",
    "url": "https://fdc.nal.usda.gov/fdc-datasets/FoodData_Central_foundation_food_json_2026-10-29.zip",
    "declaredSizeOnPage": {"zip": "681K", "unzipped": "9M"},
    "actualSize": {"zipBytes": 696866, "unzippedBytes": 9349340},
    "sizeMismatch": False,
    "topLevelKey": "FoundationFoods",
    "foodKeys": ["foodClass", "description", "foodNutrients", "foodAttributes",
                 "nutrientConversionFactors", "isHistoricalReference", "ndbNumber",
                 "dataType", "foodCategory", "fdcId", "foodPortions",
                 "publicationDate", "inputFoods"],
    "foodNutrientKeys": ["type", "id", "nutrient", "dataPoints",
                         "foodNutrientDerivation", "median", "amount"],
    "selfContained": True,
    "whyUsed": ("CSV 包缺 food / food_nutrient，无法把结果落到食物上；"
                "同版本 JSON 自带食物、成分、derivation，可作为主数据源。"
                "两者通过 foodNutrient.id == sub_sample_result.food_nutrient_id 关联"),
}

# derivation code 是**外键解析后的 code**，不是 derivation_id
DERIVATION_CODES = {
    "A": {"description": "Analytical", "zh": "分析获得",
          "impliesMethod": False,
          "note": "只表示「分析获得」，不等于已确定具体实验方法"},
    "AS": {"description": "Summed", "zh": "求和获得",
           "impliesMethod": False,
           "note": "**本身是派生值**：由分项求和得到，不是独立测定"},
    "NC": {"description": "Calculated", "zh": "计算获得",
           "impliesMethod": False,
           "note": "计算值，不是测定值"},
}


def structure_diff() -> Dict:
    """把"官方 Oct2020 字典"与"实际 2026-10 包"逐项对比。

    缺失、增加、变化全部列出，**不静默忽略**。
    """
    declared = set(USDA_TABLES)                 # 字典里按 PDF 登记的表
    actual_files = set(FOUNDATION_CSV_2026_10["files"])
    actual_tables = {f[:-4] for f in actual_files}

    missing = sorted(declared - actual_tables)  # 字典有、包里没有
    added = sorted(actual_tables - declared)    # 包里有、字典没有

    field_changes: List[Dict] = []
    for table in sorted(declared & actual_tables):
        declared_fields = set(USDA_TABLES[table]["fields"])
        actual_fields = set(FOUNDATION_CSV_2026_10["files"][table + ".csv"])
        if declared_fields == actual_fields:
            continue
        field_changes.append({
            "table": table,
            "declaredOnly": sorted(declared_fields - actual_fields),
            "actualOnly": sorted(actual_fields - declared_fields),
        })

    return {
        "declaredTableCount": len(declared),
        "actualFileCount": len(actual_files),
        "missingInPackage": missing,
        "addedInPackage": added,
        "fieldChanges": field_changes,
        "blocking": [
            "food 缺失 → 无食物名称与 data_type",
            "food_nutrient 缺失 → food_nutrient_id 无法解析到 fdc_id",
        ],
        "conclusion": ("CSV 包不自足；同版本 JSON 自足，"
                       "两者以 foodNutrient.id 关联"),
    }
