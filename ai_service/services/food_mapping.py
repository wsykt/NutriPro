# -*- coding: utf-8 -*-
"""S1.1 成分语义映射：把来源标签映射到规范概念（docs/163）。

为什么不能只看名字
------------------
同一个中文标签在不同表里可能是不同的量：

- `碳水化合物(CHO)` 可能是**按差减**（100−水分−蛋白−脂肪−灰分，含膳食纤维），
  也可能是**可利用碳水**（不含纤维）——两者不可直接比较
- `维生素A` 的 `μg` 可能是 **μg RE**（视黄醇当量）或 **μg RAE**
- `α-TE` 只写了当量缩写，**没写是哪种维生素**
- `合计(Total)` 连"合计什么"都没写，只靠分组上下文

所以映射要同时记 **定义、单位体系、基准、测定/计算方法**，而不只是名字。

三条硬规则
----------
1. **未确定就保持未确定**。不要求凑成"31/31 精确映射"，
   硬凑出来的精确比诚实的不确定更有害。
2. **总纤维与分项是三个概念，但只出现总纤维时不虚构另外两项的值**。
   概念可以建全，观察值不能补。
3. **映射完成不等于数值可用**。映射只改"这个标签是什么意思"，
   不改 `pending`、不改 `activation_allowed`、不补零、不改原始 186 条。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional

MAPPING_VERSION = "map/v1"
MAPPING_RULE_VERSION = "mapping-rule/v1"

# 项目类型：这是"这一行是什么"，不是"这个数是多少"
ITEM_TYPES = ("nutrient_content", "food_attribute", "group_total", "undefined")
ITEM_TYPE_LABELS = {
    "nutrient_content": "营养成分",
    "food_attribute": "食物属性",
    "group_total": "分组或汇总项",
    "undefined": "未明确",
}

# 映射关系：来源标签与规范概念的宽窄关系
RELATIONS = ("exact", "broader", "narrower", "undetermined")
RELATION_LABELS = {
    "exact": "精确",
    "broader": "较宽",       # 来源标签覆盖的范围比概念大
    "narrower": "较窄",      # 来源标签覆盖的范围比概念小
    "undetermined": "未确定",
}

# 单位与表达体系：质量、能量、百分比、当量 —— 四类不能混算
UNIT_SYSTEMS = ("mass", "energy", "percent", "equivalent", "unknown")

# 审核状态：本层一律 pending
REVIEW_STATUSES = ("pending", "reviewed", "passed", "rejected")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


# ---------------------------------------------------------------- 规范概念

# 每个概念声明：维度、规范单位、单位体系、所属族、聚合角色。
# `hasSourceLabel` 为 False 表示"概念存在，但本来源没有对应标签" ——
# 这时**不产生任何观察值**，只是让"缺哪一项"变得可表达。
CONCEPTS: Dict[str, Dict] = {
    # --- 能量与宏量 ---
    "energy": {"label": "能量", "dimension": "energy", "canonicalUnit": "kJ",
               "unitSystem": "energy", "family": "energy", "hasSourceLabel": True},
    "water": {"label": "水分", "dimension": "mass", "canonicalUnit": "g",
              "unitSystem": "mass", "family": "proximate", "hasSourceLabel": True},
    "protein_total": {"label": "蛋白质（总量）", "dimension": "mass", "canonicalUnit": "g",
                      "unitSystem": "mass", "family": "proximate", "hasSourceLabel": True},
    "fat_total": {"label": "脂肪（总量）", "dimension": "mass", "canonicalUnit": "g",
                  "unitSystem": "mass", "family": "proximate", "hasSourceLabel": True},
    "ash": {"label": "灰分", "dimension": "mass", "canonicalUnit": "g",
            "unitSystem": "mass", "family": "proximate", "hasSourceLabel": True},
    "carbohydrate_by_difference": {
        "label": "碳水化合物（差减法）", "dimension": "mass", "canonicalUnit": "g",
        "unitSystem": "mass", "family": "carbohydrate", "hasSourceLabel": False,
        "definition": "100 − 水分 − 蛋白质 − 脂肪 − 灰分；**含膳食纤维**"},
    "carbohydrate_available": {
        "label": "可利用碳水化合物", "dimension": "mass", "canonicalUnit": "g",
        "unitSystem": "mass", "family": "carbohydrate", "hasSourceLabel": False,
        "definition": "不含膳食纤维的碳水；与差减法不可直接比较"},
    "cholesterol": {"label": "胆固醇", "dimension": "mass", "canonicalUnit": "mg",
                    "unitSystem": "mass", "family": "lipid", "hasSourceLabel": True},

    # --- 膳食纤维：三个独立概念 ---
    "dietary_fiber_total": {
        "label": "总膳食纤维", "dimension": "mass", "canonicalUnit": "g",
        "unitSystem": "mass", "family": "dietary_fiber", "hasSourceLabel": True,
        "definition": "可溶 + 不溶的总和；测定方法（酶重量法等）决定具体含义"},
    "dietary_fiber_soluble": {
        "label": "可溶性膳食纤维", "dimension": "mass", "canonicalUnit": "g",
        "unitSystem": "mass", "family": "dietary_fiber", "hasSourceLabel": False,
        "aggregationRole": "fiber_component"},
    "dietary_fiber_insoluble": {
        "label": "不溶性膳食纤维", "dimension": "mass", "canonicalUnit": "g",
        "unitSystem": "mass", "family": "dietary_fiber", "hasSourceLabel": False,
        "aggregationRole": "fiber_component"},

    # --- 维生素 ---
    "carotene_total": {"label": "胡萝卜素（总量）", "dimension": "mass",
                       "canonicalUnit": "μg", "unitSystem": "mass",
                       "family": "vitamin", "hasSourceLabel": True,
                       "definition": "类胡萝卜素总量，不等于 β-胡萝卜素单项"},
    "vitamin_a_re": {"label": "维生素A（视黄醇当量）", "dimension": "mass",
                     "canonicalUnit": "μg RE", "unitSystem": "equivalent",
                     "family": "vitamin", "hasSourceLabel": False},
    "vitamin_a_rae": {"label": "维生素A（视黄醇活性当量）", "dimension": "mass",
                      "canonicalUnit": "μg RAE", "unitSystem": "equivalent",
                      "family": "vitamin", "hasSourceLabel": False},
    "vitamin_e_alpha_te": {"label": "维生素E（α-生育酚当量）", "dimension": "mass",
                           "canonicalUnit": "mg α-TE", "unitSystem": "equivalent",
                           "family": "vitamin", "hasSourceLabel": False},
    "thiamin": {"label": "硫胺素", "dimension": "mass", "canonicalUnit": "mg",
                "unitSystem": "mass", "family": "vitamin", "hasSourceLabel": True},
    "riboflavin": {"label": "核黄素", "dimension": "mass", "canonicalUnit": "mg",
                   "unitSystem": "mass", "family": "vitamin", "hasSourceLabel": True},
    "niacin": {"label": "烟酸", "dimension": "mass", "canonicalUnit": "mg",
               "unitSystem": "mass", "family": "vitamin", "hasSourceLabel": True},
    "vitamin_c": {"label": "维生素C", "dimension": "mass", "canonicalUnit": "mg",
                  "unitSystem": "mass", "family": "vitamin", "hasSourceLabel": True},

    # --- 矿物质 ---
    "calcium": {"label": "钙", "dimension": "mass", "canonicalUnit": "mg",
                "unitSystem": "mass", "family": "mineral", "hasSourceLabel": True},
    "phosphorus": {"label": "磷", "dimension": "mass", "canonicalUnit": "mg",
                   "unitSystem": "mass", "family": "mineral", "hasSourceLabel": True},
    "potassium": {"label": "钾", "dimension": "mass", "canonicalUnit": "mg",
                  "unitSystem": "mass", "family": "mineral", "hasSourceLabel": True},
    "sodium": {"label": "钠", "dimension": "mass", "canonicalUnit": "mg",
               "unitSystem": "mass", "family": "mineral", "hasSourceLabel": True},
    "magnesium": {"label": "镁", "dimension": "mass", "canonicalUnit": "mg",
                  "unitSystem": "mass", "family": "mineral", "hasSourceLabel": True},
    "iron": {"label": "铁", "dimension": "mass", "canonicalUnit": "mg",
             "unitSystem": "mass", "family": "mineral", "hasSourceLabel": True},
    "zinc": {"label": "锌", "dimension": "mass", "canonicalUnit": "mg",
             "unitSystem": "mass", "family": "mineral", "hasSourceLabel": True},
    "selenium": {"label": "硒", "dimension": "mass", "canonicalUnit": "μg",
                 "unitSystem": "mass", "family": "mineral", "hasSourceLabel": True},
    "copper": {"label": "铜", "dimension": "mass", "canonicalUnit": "mg",
               "unitSystem": "mass", "family": "mineral", "hasSourceLabel": True},
    "manganese": {"label": "锰", "dimension": "mass", "canonicalUnit": "mg",
                  "unitSystem": "mass", "family": "mineral", "hasSourceLabel": True},
    "iodine": {"label": "碘", "dimension": "mass", "canonicalUnit": "μg",
               "unitSystem": "mass", "family": "mineral", "hasSourceLabel": True},

    # --- 脂肪酸：三个分项 + 一个合计 ---
    "fatty_acid_sfa": {"label": "饱和脂肪酸", "dimension": "mass", "canonicalUnit": "g",
                       "unitSystem": "mass", "family": "fatty_acid",
                       "hasSourceLabel": True, "aggregationRole": "fiber_unrelated_component"},
    "fatty_acid_mufa": {"label": "单不饱和脂肪酸", "dimension": "mass",
                        "canonicalUnit": "g", "unitSystem": "mass",
                        "family": "fatty_acid", "hasSourceLabel": True,
                        "aggregationRole": "fiber_unrelated_component"},
    "fatty_acid_pufa": {"label": "多不饱和脂肪酸", "dimension": "mass",
                        "canonicalUnit": "g", "unitSystem": "mass",
                        "family": "fatty_acid", "hasSourceLabel": True,
                        "aggregationRole": "fiber_unrelated_component"},
    "fatty_acid_total": {"label": "脂肪酸合计", "dimension": "mass",
                         "canonicalUnit": "g", "unitSystem": "mass",
                         "family": "fatty_acid", "hasSourceLabel": False,
                         "aggregationRole": "sum_of_children",
                         "children": ["fatty_acid_sfa", "fatty_acid_mufa",
                                      "fatty_acid_pufa"]},

    # --- 食物属性 ---
    "edible_portion_ratio": {"label": "食部比例", "dimension": "ratio",
                             "canonicalUnit": "%", "unitSystem": "percent",
                             "family": "attribute", "hasSourceLabel": True,
                             "definition": "可食部占总重的比例，**不是营养成分含量**"},
}

# 不能与子项相加的概念（会把同一批脂肪酸算两遍）
SUM_OF_CHILDREN = {cid for cid, c in CONCEPTS.items()
                   if c.get("aggregationRole") == "sum_of_children"}


# ---------------------------------------------------------------- 31 条映射

def _m(label_raw, item_type, relation, unit_system, *, concept=None,
       candidates=None, unit_expected=None, ambiguity=None, notes=None,
       method_basis=None, method_evidence=None, aggregation_role=None):
    return {
        "labelRaw": label_raw,
        "itemType": item_type,
        "canonicalConcept": concept,
        "candidateConcepts": candidates or [],
        "relation": relation,
        "unitSystem": unit_system,
        "unitExpected": unit_expected,
        "methodBasis": method_basis,
        "methodEvidence": method_evidence,
        "ambiguityReason": ambiguity,
        "notes": notes,
        "aggregationRole": aggregation_role,
    }


# 31 项逐条给结论。顺序与来源页面一致，便于逐行核对。
MAPPINGS: List[Dict] = [
    # 1 食部：属性，不是营养素
    _m("食部(Edible)", "food_attribute", "exact", "percent",
       concept="edible_portion_ratio", unit_expected="%",
       notes="可食部比例；不参与任何营养合计，也不能当含量画图"),

    # 2-5 宏量
    _m("水分(Water)", "nutrient_content", "exact", "mass",
       concept="water", unit_expected="g"),
    _m("能量(Energy)", "nutrient_content", "exact", "energy",
       concept="energy", unit_expected="kJ",
       notes="kJ→kcal 只是单位换算，**不代表能量计算方法等价**；"
             "换算须记录因子与舍入，方法等价性另需证据"),
    _m("蛋白质(Protein)", "nutrient_content", "exact", "mass",
       concept="protein_total", unit_expected="g",
       notes="标签未区分粗蛋白与真蛋白；以氮×系数计的粗蛋白为常见口径，方法未核"),
    _m("脂肪(Fat)", "nutrient_content", "exact", "mass",
       concept="fat_total", unit_expected="g",
       notes="总脂肪（索氏抽提等），不等于脂肪酸合计"),

    # 6 胆固醇
    _m("胆固醇(Cholesterol)", "nutrient_content", "exact", "mass",
       concept="cholesterol", unit_expected="mg"),

    # 7 灰分
    _m("灰分(Ash)", "nutrient_content", "exact", "mass",
       concept="ash", unit_expected="g"),

    # 8 碳水：差减法 vs 可利用 —— 未确定
    _m("碳水化合物(CHO)", "nutrient_content", "undetermined", "mass",
       candidates=["carbohydrate_by_difference", "carbohydrate_available"],
       unit_expected="g",
       ambiguity="标签只写「碳水化合物(CHO)」，未说明是按差减法"
                 "（100−水分−蛋白−脂肪−灰分，含膳食纤维）还是可利用碳水（不含纤维）；"
                 "两种口径不可直接比较",
       notes="若为差减法，则与「总膳食纤维」存在包含关系，不能相加"),

    # 9 总膳食纤维
    _m("总膳食纤维(Dietary fiber)", "nutrient_content", "exact", "mass",
       concept="dietary_fiber_total", unit_expected="g",
       notes="中文标签写「总」，英文写 Dietary fiber；概念取总量口径。"
             "测定方法（酶重量法等）未核 —— 方法不同则数值不可比。"
             "**可溶性/不溶性是另外两个概念，本来源无对应标签，不补值**"),

    # 10 胡萝卜素
    _m("胡萝卜素(Carotene)", "nutrient_content", "exact", "mass",
       concept="carotene_total", unit_expected="μg",
       notes="类胡萝卜素总量，不等于 β-胡萝卜素单项；"
             "与维生素A分列，说明未折算，两者不能相加"),

    # 11 维生素A：μg 未标明是 RE 还是 RAE —— 未确定
    _m("维生素A(Vitamin)", "nutrient_content", "undetermined", "equivalent",
       candidates=["vitamin_a_re", "vitamin_a_rae"], unit_expected="μg",
       ambiguity="单位只写 μg，未标明是 μg RE（视黄醇当量）还是 μg RAE"
                 "（视黄醇活性当量）；两者折算系数不同，不可混用",
       notes="与胡萝卜素分列，推测为预成型维生素A，但这是推断不是标签定义"),

    # 12 α-TE：只写了当量缩写 —— 未确定
    _m("α-TE", "nutrient_content", "undetermined", "equivalent",
       candidates=["vitamin_e_alpha_te"], unit_expected="mg",
       ambiguity="标签只有当量缩写 α-TE，未写「维生素E」，"
                 "也未说明是否含其他生育酚/生育三烯酚的当量折算",
       notes="单位体系是当量（mg α-TE），**不能与 mg 直接相加或比较**；"
             "上一轮把它标成「非含量项」过强，本轮修正为营养成分但语义未定"),

    # 13-16 维生素
    _m("硫胺素(Thiamin)", "nutrient_content", "exact", "mass",
       concept="thiamin", unit_expected="mg"),
    _m("核黄素(Riboflavin)", "nutrient_content", "exact", "mass",
       concept="riboflavin", unit_expected="mg"),
    _m("烟酸(Niacin)", "nutrient_content", "exact", "mass",
       concept="niacin", unit_expected="mg",
       notes="标签写 Niacin（烟酸本身），非烟酸当量 NE；"
             "若原表实为 NE 则概念应为 niacin_equivalent，需原表核实"),
    _m("维生素C(Vitamin C)", "nutrient_content", "exact", "mass",
       concept="vitamin_c", unit_expected="mg"),

    # 17-27 矿物质
    _m("钙(Ca)", "nutrient_content", "exact", "mass", concept="calcium", unit_expected="mg"),
    _m("磷(P)", "nutrient_content", "exact", "mass", concept="phosphorus", unit_expected="mg"),
    _m("钾(K)", "nutrient_content", "exact", "mass", concept="potassium", unit_expected="mg"),
    _m("钠(Na)", "nutrient_content", "exact", "mass", concept="sodium", unit_expected="mg"),
    _m("镁(Mg)", "nutrient_content", "exact", "mass", concept="magnesium", unit_expected="mg"),
    _m("铁(Fe)", "nutrient_content", "exact", "mass", concept="iron", unit_expected="mg",
       notes="未区分血红素铁与非血红素铁"),
    _m("锌(Zn)", "nutrient_content", "exact", "mass", concept="zinc", unit_expected="mg"),
    _m("硒(Se)", "nutrient_content", "exact", "mass", concept="selenium", unit_expected="μg"),
    _m("铜(Cu)", "nutrient_content", "exact", "mass", concept="copper", unit_expected="mg"),
    _m("锰(Mn)", "nutrient_content", "exact", "mass", concept="manganese", unit_expected="mg"),
    _m("碘(I)", "nutrient_content", "exact", "mass", concept="iodine", unit_expected="μg",
       notes="本来源 6 条全为缺失，观察值单位为空；概念单位按规范取 μg，"
             "**这是概念声明，不是观察到的单位**"),

    # 28-30 脂肪酸分项
    _m("饱和脂肪酸(SFA)", "nutrient_content", "exact", "mass",
       concept="fatty_acid_sfa", unit_expected="g"),
    _m("单不饱和脂肪酸(MUFA)", "nutrient_content", "exact", "mass",
       concept="fatty_acid_mufa", unit_expected="g"),
    _m("多不饱和脂肪酸(PUFA)", "nutrient_content", "exact", "mass",
       concept="fatty_acid_pufa", unit_expected="g"),

    # 31 合计：连"合计什么"都没写 —— 未确定
    _m("合计(Total)", "group_total", "undetermined", "mass",
       candidates=["fatty_acid_total"], unit_expected="g",
       ambiguity="标签只写「合计(Total)」，未说明合计范围；"
                 "按所属分组推断为脂肪酸合计属于上下文推断，不是标签定义",
       notes="若是脂肪酸合计，则等于 SFA+MUFA+PUFA，"
             "**不能与三个分项一起相加**（会算两遍）",
       aggregation_role="sum_of_children"),
]


# ---------------------------------------------------------------- 校验与派生

def label_code(dataset_id: str, label_raw: str) -> str:
    """稳定机器键。不用序号，避免重排后错位。"""
    return "lbl-" + hashlib.sha256(
        f"{dataset_id}|{label_raw}".encode("utf-8")).hexdigest()[:12]


def mapping_fingerprint(dataset_id: str, mapping: Dict) -> str:
    """映射自身的指纹：概念、关系、单位体系、方法与版本变了都算变。"""
    payload = {
        "dataset": dataset_id,
        "label": mapping["labelRaw"],
        "itemType": mapping["itemType"],
        "concept": mapping["canonicalConcept"],
        "candidates": sorted(mapping.get("candidateConcepts") or []),
        "relation": mapping["relation"],
        "unitSystem": mapping["unitSystem"],
        "unitExpected": mapping.get("unitExpected"),
        "methodBasis": mapping.get("methodBasis"),
        "aggregationRole": mapping.get("aggregationRole"),
        "mappingVersion": MAPPING_VERSION,
        "ruleVersion": MAPPING_RULE_VERSION,
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate(mappings: Optional[Iterable[Dict]] = None,
             expected_labels: Optional[Iterable[str]] = None) -> List[Dict]:
    """逐项校验。返回问题列表，空列表表示通过。

    这里不"修正"任何映射 —— 校验只负责指出问题，不替人做决定。
    """
    mappings = list(MAPPINGS if mappings is None else mappings)
    problems: List[Dict] = []

    seen: Dict[str, int] = {}
    for index, m in enumerate(mappings, start=1):
        label = m.get("labelRaw", "")
        if label in seen:
            problems.append({"code": "E_DUPLICATE_LABEL",
                             "label": label,
                             "detail": f"第 {seen[label]} 与第 {index} 项重复"})
        seen[label] = index

        if m.get("itemType") not in ITEM_TYPES:
            problems.append({"code": "E_BAD_ITEM_TYPE", "label": label,
                             "detail": f"itemType={m.get('itemType')!r}"})
        if m.get("relation") not in RELATIONS:
            problems.append({"code": "E_BAD_RELATION", "label": label,
                             "detail": f"relation={m.get('relation')!r}"})
        if m.get("unitSystem") not in UNIT_SYSTEMS:
            problems.append({"code": "E_BAD_UNIT_SYSTEM", "label": label,
                             "detail": f"unitSystem={m.get('unitSystem')!r}"})

        concept = m.get("canonicalConcept")
        if concept is not None and concept not in CONCEPTS:
            problems.append({"code": "E_UNKNOWN_CONCEPT", "label": label,
                             "detail": f"概念 {concept!r} 未登记"})

        # 精确映射必须给出唯一概念；未确定必须有理由
        if m.get("relation") == "exact" and not concept:
            problems.append({"code": "E_EXACT_WITHOUT_CONCEPT", "label": label,
                             "detail": "精确映射却没有规范概念"})
        if m.get("relation") == "undetermined" and not m.get("ambiguityReason"):
            problems.append({"code": "E_UNDETERMINED_WITHOUT_REASON", "label": label,
                             "detail": "标为未确定却没写歧义原因"})
        if m.get("relation") == "undetermined" and concept is not None:
            problems.append({"code": "E_UNDETERMINED_WITH_CONCEPT", "label": label,
                             "detail": "未确定却给了唯一概念，二者矛盾"})

        # 属性/汇总项不应被当作营养成分
        if m.get("itemType") in ("food_attribute", "group_total") \
                and m.get("relation") == "exact" \
                and CONCEPTS.get(concept or "", {}).get("family") != "attribute" \
                and m.get("itemType") == "food_attribute":
            problems.append({"code": "E_ATTRIBUTE_MAPPED_AS_NUTRIENT", "label": label,
                             "detail": "属性项映射到了非属性概念"})

    if expected_labels is not None:
        expected = list(expected_labels)
        missing = [x for x in expected if x not in seen]
        extra = [x for x in seen if x not in expected]
        if missing:
            problems.append({"code": "E_LABEL_UNMAPPED",
                             "detail": f"这些来源标签没有映射结果: {missing}"})
        if extra:
            problems.append({"code": "E_LABEL_UNKNOWN",
                             "detail": f"这些映射标签在来源里不存在: {extra}"})

    return problems


def summary(mappings: Optional[Iterable[Dict]] = None) -> Dict:
    mappings = list(MAPPINGS if mappings is None else mappings)
    by_relation: Dict[str, int] = {}
    by_type: Dict[str, int] = {}
    by_unit: Dict[str, int] = {}
    for m in mappings:
        by_relation[m["relation"]] = by_relation.get(m["relation"], 0) + 1
        by_type[m["itemType"]] = by_type.get(m["itemType"], 0) + 1
        by_unit[m["unitSystem"]] = by_unit.get(m["unitSystem"], 0) + 1
    return {
        "total": len(mappings),
        "byRelation": by_relation,
        "byItemType": by_type,
        "byUnitSystem": by_unit,
        "undetermined": sum(1 for m in mappings if m["relation"] == "undetermined"),
        "exact": sum(1 for m in mappings if m["relation"] == "exact"),
    }


def undetermined(mappings: Optional[Iterable[Dict]] = None) -> List[Dict]:
    """未确定清单：这些项**不是失败**，是"按现有证据只能到这"。"""
    mappings = list(MAPPINGS if mappings is None else mappings)
    return [{
        "labelRaw": m["labelRaw"],
        "itemType": m["itemType"],
        "itemTypeLabel": ITEM_TYPE_LABELS[m["itemType"]],
        "candidateConcepts": m.get("candidateConcepts") or [],
        "unitSystem": m["unitSystem"],
        "unitExpected": m.get("unitExpected"),
        "ambiguityReason": m.get("ambiguityReason"),
        "whatWouldResolve": _resolution_hint(m["labelRaw"]),
    } for m in mappings if m["relation"] == "undetermined"]


def _resolution_hint(label: str) -> str:
    """要什么证据才能从"未确定"往前走一步。

    注意：**不是只有"完整标签"一条路**。分组标题、表头、脚注、
    成分字典、官方定义都是有效证据 —— 只认孤立标签会永远卡住。
    """
    hints = {
        "碳水化合物(CHO)": ("① 表头/脚注的定义说明；② 成分字典条目；"
                            "③ 用「100−(水分+蛋白+脂肪+灰分)」与 CHO 逐条对照，"
                            "**能发现异常但不能单独证明**采用差减法"),
        "维生素A(Vitamin)": ("① 表头单位说明（μg RE / μg RAE）；② 该分组脚注；"
                              "③ 官方定义文档。未核前 RE 与 RAE 分别保留，不互换"),
        "α-TE": ("① 该行完整标签（是否写作「维生素E(α-TE)」）；② 表头当量折算说明；"
                 "③ 成分字典条目；④ 官方定义。不能只等完整标签"),
        "合计(Total)": ("① 分组标题（已有：脂肪酸）；② 表头说明；③ 脚注。"
                         "分组标题与脚注本来就是有效上下文，应保存并审核，"
                         "不能因为标签孤立就永远不判"),
    }
    return hints.get(label, "需要原表定义、表头说明、脚注或成分字典中的任一项")


# ---------------------------------------------------------------- 上下文证据

# 证据类型：孤立标签只是其中一种，不能当成唯一来源
EVIDENCE_TYPES = ("label", "group_title", "table_header", "footnote",
                  "component_dictionary", "official_definition",
                  "composition_check")


# 来源页面的分组标题。分组标题本身就是**证据**（尤其对"合计"这种孤立标签），
# 所以单独登记，而不是只存在库里当装饰字段。
SOURCE_GROUPS = {
    "食部(Edible)": "能量与相关成分", "水分(Water)": "能量与相关成分",
    "能量(Energy)": "能量与相关成分", "蛋白质(Protein)": "能量与相关成分",
    "脂肪(Fat)": "能量与相关成分", "胆固醇(Cholesterol)": "能量与相关成分",
    "灰分(Ash)": "能量与相关成分", "碳水化合物(CHO)": "能量与相关成分",
    "总膳食纤维(Dietary fiber)": "能量与相关成分",
    "胡萝卜素(Carotene)": "维生素", "维生素A(Vitamin)": "维生素",
    "α-TE": "维生素", "硫胺素(Thiamin)": "维生素",
    "核黄素(Riboflavin)": "维生素", "烟酸(Niacin)": "维生素",
    "维生素C(Vitamin C)": "维生素",
    "钙(Ca)": "矿物质", "磷(P)": "矿物质", "钾(K)": "矿物质",
    "钠(Na)": "矿物质", "镁(Mg)": "矿物质", "铁(Fe)": "矿物质",
    "锌(Zn)": "矿物质", "硒(Se)": "矿物质", "铜(Cu)": "矿物质",
    "锰(Mn)": "矿物质", "碘(I)": "矿物质",
    "饱和脂肪酸(SFA)": "脂肪酸", "单不饱和脂肪酸(MUFA)": "脂肪酸",
    "多不饱和脂肪酸(PUFA)": "脂肪酸", "合计(Total)": "脂肪酸",
}


def _evidence(kind: str, text: Optional[str], locator: Optional[str] = None,
              obtained: bool = True) -> Dict:
    return {"type": kind, "text": text, "locator": locator, "obtained": obtained}


def evidence_for(label_raw: str, group_title: Optional[str] = None) -> Dict:
    """列出这条映射"已取得的证据"和"还缺的证据"。

    已取得的按实际来源填；没取得的显式写 `obtained=False`，
    而不是留空让人以为是"没有这条证据"。
    """
    group = group_title or SOURCE_GROUPS.get(label_raw)

    obtained: List[Dict] = [_evidence("label", label_raw, "详情页行标签")]
    if group:
        obtained.append(_evidence("group_title", group, "详情页分组标题"))

    still_needed: List[Dict] = []
    if label_raw == "碳水化合物(CHO)":
        still_needed = [
            _evidence("table_header", "表头是否注明「差减法」", None, False),
            _evidence("footnote", "脚注中的碳水定义", None, False),
            _evidence("component_dictionary", "成分字典条目", None, False),
            _evidence("composition_check", "100−(水分+蛋白+脂肪+灰分) 对照", "本地可算", False),
        ]
    elif label_raw == "维生素A(Vitamin)":
        still_needed = [
            _evidence("table_header", "单位说明（μg RE / μg RAE）", None, False),
            _evidence("footnote", "该分组脚注", None, False),
            _evidence("official_definition", "官方定义文档", None, False),
        ]
    elif label_raw == "α-TE":
        still_needed = [
            _evidence("label", "该行完整标签（是否含「维生素E」）", None, False),
            _evidence("table_header", "当量折算说明", None, False),
            _evidence("component_dictionary", "成分字典条目", None, False),
            _evidence("official_definition", "官方定义", None, False),
        ]
    elif label_raw == "合计(Total)":
        still_needed = [
            _evidence("table_header", "该分组表头说明", None, False),
            _evidence("footnote", "该分组脚注", None, False),
        ]

    return {
        "labelRaw": label_raw,
        "obtained": obtained,
        "stillNeeded": still_needed,
        "note": ("分组标题已取得，但仅凭分组标题不足以确定合计范围；表头与脚注仍待补"
                 if label_raw == "合计(Total)"
                 else "孤立标签不足，需补充表头/脚注/字典/官方定义中的任一项"),
    }


# ---------------------------------------------------------------- CHO 成分加总对照

def composition_probe(observations: Iterable[Dict],
                      tolerance: float = 1.0) -> Dict:
    """用「100 − (水分+蛋白+脂肪+灰分)」与 CHO 逐条对照。

    **能发现异常，不能单独证明**采用的是差减法还是加和法：

    - CHO ≈ 残差 → 与差减法**相容**（相容不等于证明）
    - CHO 明显小于残差 → 可能是不含纤维的可利用碳水，也可能另有原因
    - 缺项 → 无法计算，**不是 0**

    所以结论只写 `consistent_with_by_difference` / `not_consistent` /
    `insufficient_data`，不写"已确定为差减法"。
    """
    by_food: Dict[str, Dict[str, Optional[float]]] = {}
    for obs in observations:
        food_id = obs.get("sourceFoodId") or obs.get("source_food_id")
        concept = obs.get("canonicalConcept")
        if concept is None:
            concept = next((m["canonicalConcept"] for m in MAPPINGS
                            if m["labelRaw"] == obs.get("labelRaw")), None)
        if concept not in ("water", "protein_total", "fat_total", "ash"):
            if obs.get("labelRaw") != "碳水化合物(CHO)":
                continue
            concept = "cho"          # 对照用，不代表已认定它就是差减法
        value = obs.get("value", obs.get("value_text"))
        try:
            numeric = float(value) if value not in (None, "") else None
        except (TypeError, ValueError):
            numeric = None
        by_food.setdefault(food_id, {})[concept] = numeric

    results: List[Dict] = []
    for food_id, values in by_food.items():
        cho = values.get("cho")
        parts = {k: values.get(k) for k in ("water", "protein_total",
                                            "fat_total", "ash")}
        if cho is None or any(v is None for v in parts.values()):
            results.append({
                "sourceFoodId": food_id,
                "verdict": "insufficient_data",
                "detail": "缺项，无法计算残差；缺失不是 0",
            })
            continue
        residual = round(100 - sum(parts.values()), 2)
        diff = round(cho - residual, 2)
        verdict = ("consistent_with_by_difference" if abs(diff) <= tolerance
                   else "not_consistent")
        results.append({
            "sourceFoodId": food_id,
            "cho": cho,
            "residual": residual,
            "difference": diff,
            "tolerance": tolerance,
            "verdict": verdict,
            "detail": ("与差减法相容（相容不等于证明）"
                       if verdict == "consistent_with_by_difference"
                       else "与差减法不相容；可能是可利用碳水，也可能另有原因"),
        })

    return {
        "method": "100 - (water + protein + fat + ash) vs CHO",
        "tolerance": tolerance,
        "cannotProve": ("成分加总只能发现异常，不能单独证明采用差减法还是加和法；"
                        "仍需表头/脚注/成分字典"),
        "results": results,
        "summary": {
            "consistent": sum(1 for r in results
                              if r["verdict"] == "consistent_with_by_difference"),
            "notConsistent": sum(1 for r in results if r["verdict"] == "not_consistent"),
            "insufficient": sum(1 for r in results if r["verdict"] == "insufficient_data"),
        },
    }


# ---------------------------------------------------------------- 与审核层衔接

# 审核清单里用的是简称（"蛋白质"），来源标签带英文（"蛋白质(Protein)"）。
# 这一层只做**名称解析**，不做语义判断 —— 解析不到就返回未映射，不猜。
SHORT_LABEL_ALIASES = {
    "蛋白质": "蛋白质(Protein)",
    "脂肪": "脂肪(Fat)",
    "碳水化合物": "碳水化合物(CHO)",
    "能量": "能量(Energy)",
    "钙": "钙(Ca)",
    "总膳食纤维": "总膳食纤维(Dietary fiber)",
    "食部": "食部(Edible)",
    "维生素A": "维生素A(Vitamin)",
    "胡萝卜素": "胡萝卜素(Carotene)",
}


def resolve_label(label: str) -> Optional[str]:
    """把简称解析成来源标签；解析不到返回 None（不猜）。"""
    if any(m["labelRaw"] == label for m in MAPPINGS):
        return label
    return SHORT_LABEL_ALIASES.get(label)


def component_definition_for_review(label_raw: str,
                                    dataset_id: str = "cn-cfcd-nlc") -> Dict:
    """给逐字段审核用的成分定义快照。

    映射一变（概念/关系/单位体系/版本），这里的内容就变，
    审核指纹随之失效 —— 不需要另写一套失效机制。
    """
    resolved = resolve_label(label_raw)
    mapping = next((m for m in MAPPINGS if m["labelRaw"] == resolved), None)
    if mapping is None:
        return {"labelRaw": label_raw, "mappingStatus": "unmapped",
                "mappingVersion": MAPPING_VERSION}
    return {
        "labelRaw": label_raw,
        "sourceLabelRaw": mapping["labelRaw"],
        "definitionId": f"{dataset_id}:{mapping['labelRaw']}",
        "itemType": mapping["itemType"],
        "canonicalConcept": mapping["canonicalConcept"],
        "relation": mapping["relation"],
        "unitSystem": mapping["unitSystem"],
        "mappingVersion": MAPPING_VERSION,
        "ruleVersion": MAPPING_RULE_VERSION,
        "mappingFingerprint": mapping_fingerprint(dataset_id, mapping),
    }


# 纤维分项没有来源标签，但下游可能按中文名或概念 id 传进来 ——
# 守卫要认得出这些别名，否则"补值"能绕过检查。
FIBER_LABEL_ALIASES = {
    "总膳食纤维(Dietary fiber)": "dietary_fiber_total",
    "膳食纤维": "dietary_fiber_total",
    "dietary_fiber_total": "dietary_fiber_total",
    "可溶性膳食纤维": "dietary_fiber_soluble",
    "dietary_fiber_soluble": "dietary_fiber_soluble",
    "不溶性膳食纤维": "dietary_fiber_insoluble",
    "dietary_fiber_insoluble": "dietary_fiber_insoluble",
}

FIBER_CONCEPTS = ("dietary_fiber_total", "dietary_fiber_soluble",
                  "dietary_fiber_insoluble")

# 纤维三项的默认差异容差（g/100g）。只用来**标记待核**，不用来判对错。
FIBER_SUM_TOLERANCE = 0.15


def fiber_guard(observations: Iterable[Dict],
                mappings: Optional[Iterable[Dict]] = None,
                tolerance: float = FIBER_SUM_TOLERANCE) -> Dict:
    """膳食纤维守卫：区分"合法共存"与"无来源支撑的生成"。

    上一版写错了
    ------------
    上一版的规则是"同一食物同时出现总纤维与分项就报错"。
    **这是错的**：很多来源本来就分别提供总量和分项，共存不等于编造。

    正确的四条
    ----------
    1. **来源分别提供总量和分项** → 允许，分别保存，各自保留来源/方法/缺失状态
    2. **来源未提供分项，程序却生成了分项观察** → 拒绝（无来源支撑）
    3. **需要计算总量或分项** → 另存派生结果，记录输入、公式、适用条件；
       当前阶段**不支持**，所以这里只拒绝，不悄悄算
    4. **总量与分项之和不一致** → 记录待核差异，**不自动修正，也不自动判错**
       （可能是方法不同、可能有一项测错，也可能单位口径不同）

    判据是"这条观察有没有来源标签支撑"，不是"有没有同时出现"。
    """
    mappings = list(MAPPINGS if mappings is None else mappings)

    # 每个纤维概念，本来源里有哪些标签是"有支撑"的
    supported: Dict[str, set] = {}
    label_to_concept: Dict[str, str] = {}
    for m in mappings:
        concept = m.get("canonicalConcept")
        label_to_concept[m["labelRaw"]] = concept
        if concept in FIBER_CONCEPTS:
            supported.setdefault(concept, set()).add(m["labelRaw"])

    unsourced: List[Dict] = []
    coexistence: List[Dict] = []
    pending: List[Dict] = []
    present: Dict[str, Dict[str, Optional[float]]] = {}

    for obs in observations:
        label = obs.get("labelRaw")
        concept = obs.get("canonicalConcept") or label_to_concept.get(label) \
            or FIBER_LABEL_ALIASES.get(label)
        if concept not in FIBER_CONCEPTS:
            continue

        food_id = obs.get("sourceFoodId") or obs.get("source_food_id")
        has_support = label in supported.get(concept, set())

        if not has_support:
            # 来源没有这个标签，却出现了这个概念的值 → 无来源支撑的生成
            unsourced.append({
                "code": "E_FIBER_COMPONENT_UNSOURCED",
                "sourceFoodId": food_id,
                "labelRaw": label,
                "concept": concept,
                "detail": (f"概念 {concept} 在本来源没有任何标签支撑"
                           f"（标签 {label!r} 不属于该概念），"
                           "属于无来源支撑的生成"),
            })
            continue

        value = obs.get("value")
        if value is None:
            value = obs.get("value_text")
        try:
            numeric = float(value) if value is not None and value != "" else None
        except (TypeError, ValueError):
            numeric = None
        present.setdefault(food_id, {})[concept] = numeric

    for food_id, values in present.items():
        has_total = "dietary_fiber_total" in values
        components = {k: v for k, v in values.items()
                      if k in ("dietary_fiber_soluble", "dietary_fiber_insoluble")}
        if has_total and components:
            # 合法共存：来源分别给了总量和分项
            coexistence.append({
                "sourceFoodId": food_id,
                "concepts": sorted(values),
                "detail": "来源分别提供总量与分项，分别保存，不合并",
            })
            total = values.get("dietary_fiber_total")
            known = {k: v for k, v in components.items() if v is not None}
            if total is not None and known:
                diff = round(total - sum(known.values()), 3)
                if abs(diff) > tolerance:
                    pending.append({
                        "code": "E_FIBER_TOTAL_MISMATCH_PENDING",
                        "sourceFoodId": food_id,
                        "total": total,
                        "components": known,
                        "difference": diff,
                        "detail": ("总量与已知分项之和不一致，记为待核差异；"
                                   "不自动修正，也不据此判错"),
                    })

    return {
        "ok": not unsourced,
        "unsourced": unsourced,
        "coexistence": coexistence,
        "pendingDifferences": pending,
        "supportedLabels": {k: sorted(v) for k, v in supported.items()},
    }


def derived_value_not_supported(*_args, **_kwargs) -> Dict:
    """派生值（如"总量−已知分项"）当前阶段不支持。

    留这个显式出口，是为了让"不支持"是一个**可被调用到并报出来的结论**，
    而不是悄悄算出来、事后没人知道公式和适用条件。
    """
    return {
        "status": "unsupported_in_this_stage",
        "code": "E_DERIVED_NOT_SUPPORTED_YET",
        "detail": ("派生值需要记录输入、公式与适用条件；"
                   "本阶段只保存来源观察值，不做计算"),
    }


def aggregation_guard(concepts: Iterable[str]) -> List[Dict]:
    """拒绝把合计项与它的子项一起相加（会算两遍）。"""
    concepts = set(concepts)
    problems = []
    for total in SUM_OF_CHILDREN:
        children = set(CONCEPTS[total].get("children") or [])
        overlap = children & concepts
        if total in concepts and overlap:
            problems.append({
                "code": "E_DOUBLE_COUNTING",
                "concept": total,
                "detail": f"{total} 与其子项 {sorted(overlap)} 同时参与求和，会重复计算",
            })
    return problems


# ---------------------------------------------------------------- 方法可比性

METHOD_COMPARABILITY = ("same", "different", "unknown", "not_applicable")


def method_comparability(left: Optional[Dict],
                         right: Optional[Dict]) -> Dict:
    """判断两边的测定方法能不能算"同一个数"。

    关键区分：**"不知道"不等于"不同"**
    ------------------------------------
    上一版方案里写过"国内方法未知、USDA 方法已知 → 方法不同"。
    这是错的：一边没有证据，只能得出 `unknown`。

    | 左边 | 右边 | 结论 |
    |---|---|---|
    | 有证据 A | 有证据 A | `same` |
    | 有证据 A | 有证据 B（A≠B） | `different` |
    | 有证据 A | 无证据 | **`unknown`** |
    | 无证据 | 有证据 | **`unknown`** |
    | 无证据 | 无证据 | **`unknown`** |

    而且 `different` 也只意味着**可能影响结果**，不能断言数值必然不同 ——
    不同方法可能给出接近甚至相同的值。

    `left` / `right` 形如 `{"method": "AOAC 991.43", "evidence": "locator/URL"}`。
    `method` 为空或证据为空，都按"无证据"处理。
    """
    def has_evidence(side: Optional[Dict]) -> bool:
        """方法名与证据都齐，才算"知道用了什么方法"。

        只有方法名没有证据，那是一个**主张**，不是证据。
        """
        if not side:
            return False
        return bool((side.get("method") or "").strip()) \
            and bool((side.get("evidence") or "").strip())

    def has_record(side: Optional[Dict]) -> bool:
        """有没有"方法记录"这件事本身（哪怕方法名或证据还不全）。"""
        if not side:
            return False
        return bool(side.get("recordPresent")) or bool((side.get("method") or "").strip())

    left_ok, right_ok = has_evidence(left), has_evidence(right)
    left_method = (left or {}).get("method")
    right_method = (right or {}).get("method")

    if not left_ok or not right_ok:
        if has_record(left) or has_record(right):
            return {"status": "unknown", "left": left_method, "right": right_method,
                    "reason": ("有一边存在方法记录但方法名或证据不全 —— "
                               "未知不等于不同")}
        return {"status": "unknown", "left": left_method, "right": right_method,
                "reason": "两边都没有方法与证据，无法判断可比性"}

    if (left_method or "").strip().lower() == (right_method or "").strip().lower():
        return {"status": "same", "left": left_method, "right": right_method,
                "reason": "方法与证据齐备且一致"}

    return {"status": "different", "left": left_method, "right": right_method,
            "reason": ("两边方法有证据且不一致 —— 可能影响结果，"
                       "不能默认等价，也不能断言数值必然不同")}


# ---------------------------------------------------------------- 落库

MAPPING_SCHEMA = """
CREATE TABLE IF NOT EXISTS nutrient_mapping (
    mapping_id         TEXT PRIMARY KEY,
    dataset_id         TEXT NOT NULL,
    label_raw          TEXT NOT NULL,
    label_code         TEXT NOT NULL,
    component_group    TEXT,
    item_type          TEXT NOT NULL,
    canonical_concept  TEXT,
    candidate_concepts TEXT,          -- JSON 数组
    relation           TEXT NOT NULL,
    unit_system        TEXT NOT NULL,
    unit_expected      TEXT,
    unit_observed      TEXT,
    method_basis       TEXT,
    method_evidence    TEXT,
    ambiguity_reason   TEXT,
    notes              TEXT,
    aggregation_role   TEXT,
    review_status      TEXT NOT NULL DEFAULT 'pending',
    mapping_version    TEXT NOT NULL,
    rule_version       TEXT NOT NULL,
    fingerprint        TEXT NOT NULL,
    applied_at         TEXT NOT NULL,
    UNIQUE(dataset_id, label_raw, mapping_version),
    CHECK (item_type IN ('nutrient_content','food_attribute','group_total','undefined')),
    CHECK (relation IN ('exact','broader','narrower','undetermined')),
    CHECK (unit_system IN ('mass','energy','percent','equivalent','unknown')),
    CHECK (review_status IN ('pending','reviewed','passed','rejected')),
    CHECK (relation <> 'undetermined' OR ambiguity_reason IS NOT NULL),
    CHECK (relation <> 'exact' OR canonical_concept IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS mapping_version_log (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id         TEXT,
    mapping_version    TEXT NOT NULL,
    rule_version       TEXT NOT NULL,
    action             TEXT NOT NULL,
    label_count        INTEGER,
    undetermined_count INTEGER,
    detail             TEXT,
    created_at         TEXT NOT NULL
);

-- 派生缓存：映射一变，缓存整体作废；**原始观察不动**
CREATE TABLE IF NOT EXISTS derived_cache (
    cache_key          TEXT PRIMARY KEY,
    mapping_version    TEXT NOT NULL,
    payload            TEXT,
    valid              INTEGER NOT NULL DEFAULT 1,
    invalidated_reason TEXT,
    built_at           TEXT NOT NULL
);
"""


def ensure_mapping_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(MAPPING_SCHEMA)
    conn.commit()


def apply_mappings(db_path: Path, dataset_id: str = "cn-cfcd-nlc",
                   mappings: Optional[Iterable[Dict]] = None,
                   observed_units: Optional[Dict[str, Optional[str]]] = None,
                   group_by_label: Optional[Dict[str, str]] = None) -> Dict:
    """把映射写进 staging 库。

    只写映射表与版本日志，**不碰 `nutrient_observation`**。
    映射版本变化时，把旧版本的派生缓存标记为失效。
    """
    mappings = list(MAPPINGS if mappings is None else mappings)
    observed_units = observed_units or {}
    group_by_label = group_by_label or {}

    problems = validate(mappings)
    if problems:
        return {"status": "invalid", "problems": problems, "written": 0}

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    ensure_mapping_schema(conn)

    previous = conn.execute(
        "SELECT mapping_version, MAX(id) AS id FROM mapping_version_log "
        "WHERE dataset_id=? AND action='applied' GROUP BY mapping_version "
        "ORDER BY id DESC LIMIT 1", (dataset_id,)).fetchone()

    written = 0
    for m in mappings:
        code = label_code(dataset_id, m["labelRaw"])
        fingerprint = mapping_fingerprint(dataset_id, m)
        mapping_id = hashlib.sha256(
            f"{dataset_id}|{m['labelRaw']}|{MAPPING_VERSION}".encode("utf-8")
        ).hexdigest()[:20]
        conn.execute(
            """INSERT INTO nutrient_mapping
               (mapping_id, dataset_id, label_raw, label_code, component_group,
                item_type, canonical_concept, candidate_concepts, relation,
                unit_system, unit_expected, unit_observed, method_basis,
                method_evidence, ambiguity_reason, notes, aggregation_role,
                review_status, mapping_version, rule_version, fingerprint,
                applied_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(dataset_id, label_raw, mapping_version) DO UPDATE SET
                 item_type=excluded.item_type,
                 canonical_concept=excluded.canonical_concept,
                 candidate_concepts=excluded.candidate_concepts,
                 relation=excluded.relation,
                 unit_system=excluded.unit_system,
                 unit_expected=excluded.unit_expected,
                 unit_observed=excluded.unit_observed,
                 ambiguity_reason=excluded.ambiguity_reason,
                 notes=excluded.notes,
                 aggregation_role=excluded.aggregation_role,
                 fingerprint=excluded.fingerprint,
                 applied_at=excluded.applied_at""",
            (mapping_id, dataset_id, m["labelRaw"], code,
             group_by_label.get(m["labelRaw"]), m["itemType"],
             m["canonicalConcept"],
             json.dumps(m.get("candidateConcepts") or [], ensure_ascii=False),
             m["relation"], m["unitSystem"], m.get("unitExpected"),
             observed_units.get(m["labelRaw"]), m.get("methodBasis"),
             m.get("methodEvidence"), m.get("ambiguityReason"), m.get("notes"),
             m.get("aggregationRole"), "pending", MAPPING_VERSION,
             MAPPING_RULE_VERSION, fingerprint, _now()))
        written += 1

    # 版本变化 → 旧派生缓存作废（原始观察一行不动）
    invalidated = 0
    if previous and previous["mapping_version"] != MAPPING_VERSION:
        invalidated = conn.execute(
            """UPDATE derived_cache SET valid=0, invalidated_reason=?
               WHERE mapping_version<>? AND valid=1""",
            (f"mapping_version_changed:{previous['mapping_version']}->{MAPPING_VERSION}",
             MAPPING_VERSION)).rowcount

    stats = summary(mappings)
    conn.execute(
        """INSERT INTO mapping_version_log
           (dataset_id, mapping_version, rule_version, action, label_count,
            undetermined_count, detail, created_at)
           VALUES (?,?,?,?,?,?,?,?)""",
        (dataset_id, MAPPING_VERSION, MAPPING_RULE_VERSION,
         "reapplied" if previous and previous["mapping_version"] == MAPPING_VERSION
         else "applied",
         stats["total"], stats["undetermined"],
         json.dumps({"byRelation": stats["byRelation"],
                     "byItemType": stats["byItemType"]}, ensure_ascii=False),
         _now()))
    conn.commit()

    # 映射不该改观察：核对一下再报
    observations = conn.execute(
        "SELECT COUNT(*) AS n FROM nutrient_observation").fetchone()["n"]
    pending = conn.execute(
        """SELECT COUNT(*) AS n FROM nutrient_observation
           WHERE review_status<>'pending' OR activation_allowed<>0""").fetchone()["n"]
    conn.close()

    return {
        "status": "ok",
        "mappingVersion": MAPPING_VERSION,
        "ruleVersion": MAPPING_RULE_VERSION,
        "written": written,
        "stats": stats,
        "invalidatedCacheRows": invalidated,
        "observationsUnchanged": observations,
        "observationsNotPending": pending,
    }


def unmapped_baseline(labels: Iterable[str]) -> List[Dict]:
    """"映射前"的基线：每个标签都还没有结论。

    用它来做版本差异的起点 —— 不是为了好看，
    而是为了能回答"这一版到底把哪些从'没结论'变成了'有结论'"。
    """
    return [{
        "labelRaw": label,
        "itemType": "undefined",
        "canonicalConcept": None,
        "candidateConcepts": [],
        "relation": "undetermined",
        "unitSystem": "unknown",
        "unitExpected": None,
        "methodBasis": None,
        "methodEvidence": None,
        "ambiguityReason": "尚未建立映射",
        "notes": None,
        "aggregationRole": None,
    } for label in labels]


_DIFF_FIELDS = ("itemType", "canonicalConcept", "relation", "unitSystem",
                "unitExpected", "aggregationRole")


def diff_mappings(before: Iterable[Dict], after: Iterable[Dict]) -> Dict:
    """逐标签逐字段比较两版映射。

    只报"变了的字段"，不报整条 —— 版本差异要能一眼看出动了哪几处。
    """
    before_by = {m["labelRaw"]: m for m in before}
    after_by = {m["labelRaw"]: m for m in after}

    changes: List[Dict] = []
    for label in sorted(set(before_by) | set(after_by)):
        old = before_by.get(label)
        new = after_by.get(label)
        if old is None:
            changes.append({"labelRaw": label, "change": "added"})
            continue
        if new is None:
            changes.append({"labelRaw": label, "change": "removed"})
            continue
        field_changes = {}
        for field in _DIFF_FIELDS:
            a, b = old.get(field), new.get(field)
            if a != b:
                field_changes[field] = {"from": a, "to": b}
        old_cand = sorted(old.get("candidateConcepts") or [])
        new_cand = sorted(new.get("candidateConcepts") or [])
        if old_cand != new_cand:
            field_changes["candidateConcepts"] = {"from": old_cand, "to": new_cand}
        if field_changes:
            changes.append({"labelRaw": label, "change": "modified",
                            "fields": field_changes})

    return {
        "beforeCount": len(before_by),
        "afterCount": len(after_by),
        "changedCount": len(changes),
        "changes": changes,
    }


def mapping_report(db_path: Path, dataset_id: str = "cn-cfcd-nlc") -> Dict:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    ensure_mapping_schema(conn)
    rows = [dict(r) for r in conn.execute(
        """SELECT label_raw, label_code, component_group, item_type,
                  canonical_concept, candidate_concepts, relation, unit_system,
                  unit_expected, unit_observed, ambiguity_reason, notes,
                  aggregation_role, review_status, mapping_version, rule_version
           FROM nutrient_mapping WHERE dataset_id=?
           ORDER BY rowid""", (dataset_id,))]
    versions = [dict(r) for r in conn.execute(
        "SELECT * FROM mapping_version_log WHERE dataset_id=? ORDER BY id",
        (dataset_id,))]
    obs = conn.execute(
        "SELECT COUNT(*) AS n FROM nutrient_observation").fetchone()["n"]
    cache_valid = conn.execute(
        "SELECT COUNT(*) AS n FROM derived_cache WHERE valid=1").fetchone()["n"]
    conn.close()

    by_relation: Dict[str, int] = {}
    by_type: Dict[str, int] = {}
    for r in rows:
        by_relation[r["relation"]] = by_relation.get(r["relation"], 0) + 1
        by_type[r["item_type"]] = by_type.get(r["item_type"], 0) + 1

    return {
        "dataset": dataset_id,
        "mappingVersion": MAPPING_VERSION,
        "ruleVersion": MAPPING_RULE_VERSION,
        "mappedLabels": len(rows),
        "byRelation": by_relation,
        "byItemType": by_type,
        "undeterminedCount": sum(1 for r in rows if r["relation"] == "undetermined"),
        "observations": obs,
        "validCacheRows": cache_valid,
        "versions": versions,
        "mappings": rows,
    }
