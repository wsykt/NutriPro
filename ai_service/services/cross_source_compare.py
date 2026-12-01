# -*- coding: utf-8 -*-
"""S2.4 跨来源对照：先并列证据，再决定能否比较（docs/168）。

两个**独立**障碍
----------------
1. **食物身份没有建立对应** —— 没有同一食物在三来源的记录，就没有"同一食物跨来源对照"这回事
2. **方法证据不足** —— 即使身份对上，方法未绑定到具体观察，定量比较仍不成立

把两者混成一句"都卡在方法上"，会掩盖第一个障碍：**方法查清也解决不了身份问题**。

六层分别判定，不压成一个 `unknown`
----------------------------------
| 层 | 取值 |
|---|---|
| 食物身份 | confirmed / different / pending / not_applicable |
| 成分概念 | same / related_but_different / unknown |
| 单位可比 | convertible / not_directly_convertible / unknown |
| 计量基准 | aligned / not_aligned / unknown |
| 方法证据 | bound_to_observation / component_level_only / not_found / unknown |
| 用途 | 五项分别判：独立展示 / 并列 / 同食物对账 / 定量比较 / 补值 |

**单位可比 ≠ 计量基准已对应**：单位都是 g，不代表可食部处理、每份/每100g 口径一致。

方法未知不等于禁止一切展示
--------------------------
可以展示"清楚标注来源与条件"的独立记录；同食物数值对账、合并补值、营养高低结论
才需要更严格的证据。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Dict, Iterable, List, Optional

DATASETS = ("cn-cfcd-nlc", "us-usda-fdc", "tw-tfda")

IDENTITY_VERDICTS = ("confirmed", "different", "pending", "not_applicable")
CONCEPT_VERDICTS = ("same", "related_but_different", "unknown")
UNIT_VERDICTS = ("convertible", "not_directly_convertible", "unknown")
BASIS_VERDICTS = ("aligned", "not_aligned", "unknown")
METHOD_VERDICTS = ("bound_to_observation", "component_level_only",
                   "not_found", "unknown")


# ---------------------------------------------------------------- 统一清点

def unified_inventory(db_path: Path) -> Dict:
    """三来源一页清点：版本、原件、批次、状态分布、未绑定、孤儿。"""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row

    sources = {}
    for dataset_id in DATASETS:
        dataset = conn.execute(
            "SELECT * FROM source_dataset WHERE dataset_id=?", (dataset_id,)).fetchone()
        artifacts = [dict(r) for r in conn.execute(
            """SELECT role, filename, sha256, byte_size, is_raw_http
               FROM source_artifact WHERE dataset_id=? ORDER BY role""", (dataset_id,))]
        batches = [dict(r) for r in conn.execute(
            """SELECT batch_id, status, content_version, imported_foods,
                      imported_observations, importer_version, schema_version
               FROM import_batch WHERE dataset_id=? ORDER BY started_at""", (dataset_id,))]

        foods = conn.execute(
            "SELECT COUNT(*) FROM source_food WHERE dataset_id=?",
            (dataset_id,)).fetchone()[0]
        unbound = conn.execute(
            """SELECT COUNT(*) FROM source_food
               WHERE dataset_id=? AND (binding_status='unbound' OR local_food_id IS NULL)""",
            (dataset_id,)).fetchone()[0]

        status = {r["value_status"]: r["n"] for r in conn.execute(
            """SELECT o.value_status, COUNT(*) AS n
               FROM nutrient_observation o
               JOIN source_food f ON f.source_food_id = o.source_food_id
               WHERE f.dataset_id=? GROUP BY 1""", (dataset_id,))}
        basis = {r["basis_kind"] or "<none>": r["n"] for r in conn.execute(
            """SELECT p.basis_kind, COUNT(*) AS n
               FROM observation_provenance p
               JOIN nutrient_observation o ON o.observation_id = p.observation_id
               JOIN source_food f ON f.source_food_id = o.source_food_id
               WHERE f.dataset_id=? GROUP BY 1""", (dataset_id,))} \
            if _has_table(conn, "observation_provenance") else {}
        method = {r["method_status"] or "<none>": r["n"] for r in conn.execute(
            """SELECT p.method_status, COUNT(*) AS n
               FROM observation_provenance p
               JOIN nutrient_observation o ON o.observation_id = p.observation_id
               JOIN source_food f ON f.source_food_id = o.source_food_id
               WHERE f.dataset_id=? GROUP BY 1""", (dataset_id,))} \
            if _has_table(conn, "observation_provenance") else {}

        observations = sum(status.values())
        sources[dataset_id] = {
            "name": dataset["name"] if dataset else None,
            "publisher": dataset["publisher"] if dataset else None,
            "edition": dataset["edition"] if dataset else None,
            "release": dataset["release"] if dataset else None,
            "licence": dataset["licence"] if dataset else None,
            "artifacts": artifacts,
            "batches": batches,
            "foods": foods,
            "observations": observations,
            "valueStatus": status,
            "basisKind": basis,
            "methodStatus": method,
            "unboundFoods": unbound,
        }

    orphans = {}
    for table, key, parent, parent_key in (
            ("observation_provenance", "observation_id", "nutrient_observation", "observation_id"),
            ("source_food_attribute", "source_food_id", "source_food", "source_food_id"),
            ("source_food_external_id", "source_food_id", "source_food", "source_food_id")):
        if not _has_table(conn, table):
            continue
        orphans[table] = conn.execute(
            f"SELECT COUNT(*) FROM {table} t LEFT JOIN {parent} p "
            f"ON p.{parent_key} = t.{key} WHERE p.{parent_key} IS NULL").fetchone()[0]

    total = {
        "foods": sum(s["foods"] for s in sources.values()),
        "observations": sum(s["observations"] for s in sources.values()),
        "pending": conn.execute(
            """SELECT COUNT(*) FROM nutrient_observation
               WHERE review_status='pending' AND activation_allowed=0""").fetchone()[0],
        "observationsAll": conn.execute(
            "SELECT COUNT(*) FROM nutrient_observation").fetchone()[0],
    }
    conn.close()

    return {
        "datasets": sources,
        "totals": total,
        "orphans": {**orphans, "total": sum(orphans.values())},
        "recordGranularity": _granularity(sources),
        "note": ("各来源的记录粒度不同，数量不能横向比大小；"
                 "下面逐来源解释数量是怎么来的"),
    }


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() \
        is not None


def _granularity(sources: Dict) -> Dict:
    return {
        "cn-cfcd-nlc": {
            "unit": "宽表：一行食物 × 固定 31 个成分槽位",
            "formula": "6 食物 × 31 = 186",
            "observations": sources["cn-cfcd-nlc"]["observations"],
            "whyNotComparable": "槽位固定，缺测也占位（blank 22 + not_measured 31）",
        },
        "us-usda-fdc": {
            "unit": "长表：每个食物只记录实际存在的成分，无固定槽位",
            "formula": "9 食物，成分数因食物而异，合计 613",
            "observations": sources["us-usda-fdc"]["observations"],
            "whyNotComparable": "缺失用「不出现」表达，条数不固定",
        },
        "tw-tfda": {
            "unit": "长表：一行一个分析項，104 项对每个食物全覆盖",
            "formula": "6 食物 × 104 = 624",
            "observations": sources["tw-tfda"]["observations"],
            "whyNotComparable": "矩形结构，缺测用 blank 占位",
        },
    }


# ---------------------------------------------------------------- 食物身份筛查

# 跨语言候选需要的不只是名称重合：别名、学名、加工状态都要看
IDENTITY_CHECK_FIELDS = ("名称", "别名/俗名", "学名或英文名", "品种", "部位",
                         "生熟状态", "加工状态", "干鲜状态", "是否平均记录")

# 已做过的检查位置（不是"没查"）
IDENTITY_CHECKS_DONE = {
    "cn-cfcd-nlc": ["food_name_raw（含括号内加工/状态词）", "食物类/亚类"],
    "us-usda-fdc": ["description（含形态词 raw/canned/frozen/roasted 等）", "foodCategory"],
    "tw-tfda": ["樣品名稱", "俗名", "樣品英文名稱", "內容物描述", "食品分類"],
}


def food_identity_screen(db_path: Path) -> Dict:
    """跨来源食物身份筛查。

    **只做筛查，不做自动匹配。** 名字相似只是"值得人工看一眼"的线索；
    判定要落在品种/部位/生熟/加工/干鲜/是否平均记录上。

    注意：**名称零重合只能说明名称未重合**，不能证明"没有对应食物" ——
    跨语言还需要别名、学名与加工状态辅助检查。
    """
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    foods = [dict(r) for r in conn.execute(
        """SELECT dataset_id, source_record_id, food_name_raw
           FROM source_food ORDER BY dataset_id, source_record_id""")]
    conn.close()

    by_source: Dict[str, List[Dict]] = {}
    for food in foods:
        by_source.setdefault(food["dataset_id"], []).append(food)

    pairs = []
    for i, left_source in enumerate(DATASETS):
        for right_source in DATASETS[i + 1:]:
            for left in by_source.get(left_source, []):
                for right in by_source.get(right_source, []):
                    score = _name_similarity(left["food_name_raw"], right["food_name_raw"])
                    if score > 0:
                        pairs.append({
                            "left": left["food_name_raw"], "leftId": left["source_record_id"],
                            "right": right["food_name_raw"], "rightId": right["source_record_id"],
                            "sharedTokens": score,
                        })

    return {
        "foodsBySource": {k: len(v) for k, v in by_source.items()},
        "totalFoods": len(foods),
        "pairsScreened": sum(
            len(by_source.get(a, [])) * len(by_source.get(b, []))
            for i, a in enumerate(DATASETS) for b in DATASETS[i + 1:]),
        "checksDone": IDENTITY_CHECKS_DONE,
        "requiredIdentityFields": list(IDENTITY_CHECK_FIELDS),
        "nameSimilarPairs": pairs,
        "autoMatched": 0,
        "verdict": "no_candidate_in_this_sample" if not pairs else "needs_human_review",
        "nameOverlapOnly": True,
        "caveat": ("名称零重合**只说明名称未重合**，不等于没有对应食物。"
                   "跨语言候选还需别名、学名与加工状态辅助检查；本批未做这层"),
    }


def _name_similarity(a: str, b: str) -> int:
    """极保守的字符重合计数，只用来发现"值得看一眼"的候选。"""
    def tokens(text: str) -> set:
        text = (text or "").lower()
        words = {w for w in text.replace(",", " ").split() if len(w) >= 4}
        cjk = {text[i:i + 2] for i in range(len(text) - 1)
               if all("\u4e00" <= ch <= "\u9fff" for ch in text[i:i + 2])}
        return words | cjk

    return len(tokens(a) & tokens(b))


# ---------------------------------------------------------------- 概念对照组

CONCEPT_GROUPS: List[Dict] = [
    {
        "id": "G1",
        "concept": "总膳食纤维",
        "labels": {
            "cn-cfcd-nlc": ["总膳食纤维(Dietary fiber)"],
            "us-usda-fdc": ["Fiber, total dietary"],
            "tw-tfda": ["膳食纖維"],
        },
        "conceptVerdict": "same",
        "conceptNote": ("三者都是总量口径。概念层存在对应，"
                        "但食物身份、基准及方法仍需分别判断"),
    },
    {
        "id": "G2",
        "concept": "膳食纤维分项（可溶/不溶）",
        "labels": {
            "cn-cfcd-nlc": [],
            "us-usda-fdc": ["Fiber, soluble", "Fiber, insoluble"],
            "tw-tfda": [],
        },
        "conceptVerdict": "related_but_different",
        "conceptNote": ("只有 USDA 提供分项；国内与 TFDA 都只有总量。"
                        "**不能用总量减已知分项去补另一个分项**"),
    },
    {
        "id": "G3",
        "concept": "碳水化合物",
        "labels": {
            "cn-cfcd-nlc": ["碳水化合物(CHO)"],
            "us-usda-fdc": ["Carbohydrate, by difference", "Carbohydrate, by summation"],
            "tw-tfda": ["總碳水化合物"],
        },
        "conceptVerdict": "related_but_different",
        "conceptNote": ("国内标签未说明差减法还是加和法（映射层判为未确定）；"
                        "USDA 明确分 by difference 与 by summation；TFDA 只写「總」"),
    },
    {
        "id": "G4",
        "concept": "蛋白质",
        "labels": {
            "cn-cfcd-nlc": ["蛋白质(Protein)"],
            "us-usda-fdc": ["Protein", "Nitrogen"],
            "tw-tfda": ["粗蛋白"],
        },
        "conceptVerdict": "related_but_different",
        "conceptNote": ("TFDA 明确写「粗蛋白」（按氮换算）；国内只写「蛋白质」；"
                        "USDA 另给 Nitrogen，可反推换算系数"),
    },
    {
        "id": "G5",
        "concept": "脂肪",
        "labels": {
            "cn-cfcd-nlc": ["脂肪(Fat)"],
            "us-usda-fdc": ["Total lipid (fat)", "Total fat (NLEA)"],
            "tw-tfda": ["粗脂肪"],
        },
        "conceptVerdict": "related_but_different",
        "conceptNote": ("TFDA 写「粗脂肪」；USDA 有 Total lipid 与 NLEA 两个口径；"
                        "国内只写「脂肪」"),
    },
    {
        "id": "G6a",
        "concept": "能量（熱量，未修正）",
        "labels": {
            "cn-cfcd-nlc": ["能量(Energy)"],
            "us-usda-fdc": ["Energy"],
            "tw-tfda": ["熱量"],
        },
        "conceptVerdict": "related_but_different",
        "conceptNote": ("TFDA 的「熱量」与「修正熱量」是**两个不同的量**，"
                        "本组只放「熱量」，修正值单列 G6b。"
                        "USDA 同一食物同时给 kJ 与 kcal，且 derivation=NC（计算值）"),
    },
    {
        "id": "G6b",
        "concept": "能量（修正熱量）",
        "labels": {
            "cn-cfcd-nlc": [],
            "us-usda-fdc": [],
            "tw-tfda": ["修正熱量"],
        },
        "conceptVerdict": "unknown",
        "conceptNote": ("只有 TFDA 提供「修正熱量」。它是否等同于其他来源的能量口径，"
                        "**本批没有依据**，不能因为都叫能量就并进 G6a"),
    },
    {
        "id": "G7",
        "concept": "维生素A",
        "labels": {
            "cn-cfcd-nlc": ["维生素A(Vitamin)"],
            "us-usda-fdc": ["Vitamin A, RAE", "Retinol"],
            "tw-tfda": ["視網醇當量(RE)", "維生素A總量(IU)"],
        },
        "conceptVerdict": "related_but_different",
        "conceptNote": ("国内 μg 未标明 RE/RAE（未确定）；USDA 是 RAE；"
                        "TFDA 同时给 RE 与 IU。单位体系不同，不可直接互换"),
    },
    {
        "id": "G8a",
        "concept": "维生素E（当量表达 α-TE）",
        "labels": {
            "cn-cfcd-nlc": ["α-TE"],
            "us-usda-fdc": [],
            "tw-tfda": ["α-維生素E當量(α-TE)"],
        },
        "conceptVerdict": "same",
        "conceptNote": ("国内与 TFDA 都是 α-生育酚当量表达（mg α-TE）。"
                        "USDA 不给当量表达，单列 G8b。"
                        "**当量体系与质量体系不是同一个量**"),
    },
    {
        "id": "G8b",
        "concept": "维生素E（alpha-生育酚质量）",
        "labels": {
            "cn-cfcd-nlc": [],
            "us-usda-fdc": ["Vitamin E (alpha-tocopherol)"],
            "tw-tfda": ["α-生育酚"],
        },
        "conceptVerdict": "related_but_different",
        "conceptNote": ("USDA 与 TFDA 给 alpha-生育酚的质量（mg）。"
                        "与 G8a 的当量表达是不同量纲，不能因为都叫维生素E就合并"),
    },
]


def concept_evidence(db_path: Path, group: Dict) -> Dict:
    """把该组在三来源里的实际观察并列出来 —— 原值、单位、基准、缺失状态。"""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    evidence: Dict[str, Dict] = {}

    # 各来源实际记录了哪些"可食部/废弃"类属性 —— 用来把基准问题说具体
    edible_attrs: Dict[str, List[str]] = {}
    if _has_table(conn, "source_food_attribute"):
        for r in conn.execute(
                """SELECT f.dataset_id, a.name, COUNT(*) AS n
                   FROM source_food_attribute a
                   JOIN source_food f ON f.source_food_id = a.source_food_id
                   GROUP BY 1, 2"""):
            edible_attrs.setdefault(r["dataset_id"], []).append(f"{r['name']}({r['n']})")

    for dataset_id, names in group["labels"].items():
        names = list(names or [])
        if not names:
            evidence[dataset_id] = {"status": "label_absent", "labels": [],
                                    "counts": {}, "unitsWithValue": [],
                                    "basisKinds": [], "edibleBasisValues": [],
                                    "methodStatuses": [], "sample": [],
                                    "note": "该来源没有对应标签"}
            continue
        rows = []
        placeholders = ", ".join("?" for _ in names)
        for r in conn.execute(
                f"""SELECT d.label_raw, o.value_text, o.unit, o.value_status,
                           f.source_record_id, f.food_name_raw, f.basis_text,
                           f.edible_basis, p.derivation_code, p.method_status,
                           p.basis_kind
                    FROM nutrient_observation o
                    JOIN source_food f ON f.source_food_id = o.source_food_id
                    JOIN nutrient_definition d ON d.definition_id = o.definition_id
                    LEFT JOIN observation_provenance p
                           ON p.observation_id = o.observation_id
                    WHERE f.dataset_id=? AND d.label_raw IN ({placeholders})
                    ORDER BY f.source_record_id, d.label_raw""",
                (dataset_id, *names)):
            rows.append({
                "label": r["label_raw"],
                "foodId": r["source_record_id"],
                "food": r["food_name_raw"],
                "rawValue": r["value_text"],
                "unit": r["unit"],
                "status": r["value_status"],
                "basis": r["basis_kind"] or r["basis_text"],
                "edibleBasis": r["edible_basis"],
                "derivation": r["derivation_code"],
                "method": r["method_status"],
            })
        statuses: Dict[str, int] = {}
        for row in rows:
            statuses[row["status"]] = statuses.get(row["status"], 0) + 1
        valued = [r for r in rows if r["status"] in ("reported", "zero", "non_numeric")]
        evidence[dataset_id] = {
            "status": "present" if rows else "label_absent",
            "labels": sorted({r["label"] for r in rows}),
            "counts": statuses,
            "unitsWithValue": sorted({str(r["unit"]) for r in valued}),
            "basisKinds": sorted({str(r["basis"]) for r in valued}),
            "edibleBasisValues": sorted({str(r["edibleBasis"]) for r in rows}),
            "methodStatuses": sorted({str(r["method"]) for r in rows}),
            "edibleAttributes": edible_attrs.get(dataset_id, []),
            "sample": valued[:3] or rows[:3],
        }
    conn.close()
    return evidence


def _unit_system(unit: Optional[str]) -> str:
    if unit in ("g", "mg", "ug", "µg", "μg"):
        return "mass"
    if unit in ("kcal", "kJ"):
        return "energy"
    if unit in ("I.U.", "IU"):
        return "international_unit"
    return "unknown"


def assess_group(group: Dict, evidence: Dict,
                 method_evidence: Optional[Dict] = None) -> Dict:
    """六层分别判定，**不压成一个总状态**。"""
    present = [k for k, v in evidence.items() if v["status"] == "present"]

    # --- 层 2 成分概念 ---
    concept = group["conceptVerdict"]

    # --- 层 3 单位可比（只看有值的行）---
    systems, unknown_units = set(), set()
    for dataset_id in present:
        for unit in evidence[dataset_id]["unitsWithValue"]:
            system = _unit_system(unit)
            systems.add(system)
            if system == "unknown":
                unknown_units.add(unit)

    if not systems:
        unit, unit_note = "unknown", "没有可判定单位的有值记录"
    elif unknown_units:
        unit, unit_note = "unknown", f"存在无法判定的单位：{sorted(unknown_units)}"
    elif len(systems) == 1:
        unit = "convertible"
        unit_note = f"单位体系一致（{sorted(systems)[0]}）"
    else:
        unit = "not_directly_convertible"
        unit_note = f"单位体系不同：{sorted(systems)}"

    # --- 层 4 计量基准（与单位是两件事）---
    basis_kinds, edible = set(), set()
    edible_facts = {}
    for dataset_id in present:
        basis_kinds.update(evidence[dataset_id].get("basisKinds") or [])
        edible.update(evidence[dataset_id].get("edibleBasisValues") or [])
        attrs = evidence[dataset_id].get("edibleAttributes") or []
        if attrs:
            edible_facts[dataset_id] = attrs

    if not basis_kinds:
        basis, basis_note = "unknown", "没有可判定的基准记录"
    elif len(basis_kinds) > 1 or any(e in ("None", "null", "") for e in edible):
        basis = "unknown"
        detail = "；".join(f"{k} 记录了 {'、'.join(v)}" for k, v in edible_facts.items())
        basis_note = ("基准口径未对齐，对应关系未建立："
                      + (detail + "；" if detail else "")
                      + "三者对可食部/废弃的处理方式不同（国内单列食部%、"
                        "TFDA 有廢棄率但未换算、USDA 用 refuse 另表且本批未导入），"
                        "且均未声明数值是否按可食部计")
    else:
        basis, basis_note = "aligned", f"基准一致：{sorted(basis_kinds)}"

    # --- 层 5 方法证据 ---
    method, method_note = _method_verdict(present, evidence, method_evidence)

    # --- 层 6 用途：五项分别判 ---
    usage = {
        "standaloneRecordDisplay": True,
        "sideBySideEvidence": len(present) >= 2,
        "sameFoodReconciliation": False,
        "quantitativeComparison": False,
        "imputation": False,
        "note": ("独立记录可展示（须标注来源、基准与缺失状态）；并列证据"
                 + ("允许" if len(present) >= 2 else "不允许")
                 + "；同食物对账与定量比较需身份+基准+方法同时成立；补值一律不允许"),
    }

    return {
        "id": group["id"],
        "concept": group["concept"],
        "layers": {
            "foodIdentity": {
                "verdict": "not_applicable",
                "note": "概念级对照，不涉及具体食物配对；食物级见 identity-screen",
            },
            "concept": {"verdict": concept, "note": group["conceptNote"]},
            "unit": {"verdict": unit, "note": unit_note},
            "basis": {"verdict": basis, "note": basis_note},
            "method": {"verdict": method, "note": method_note},
            "usage": usage,
        },
        "evidence": evidence,
        "blocking": _blocking(concept, unit, basis, method, present),
    }


def _method_verdict(present: List[str], evidence: Dict,
                    method_evidence: Optional[Dict]) -> tuple:
    """方法证据的四种状态，区分"没找到"与"只有成分级"。"""
    statuses = set()
    for dataset_id in present:
        for status in evidence[dataset_id].get("methodStatuses") or []:
            statuses.add(status)

    if "nutrient_level_single_candidate" in statuses or \
            "nutrient_level_only" in statuses:
        return ("component_level_only",
                "存在成分级候选方法，但**无法绑定到具体观察**；"
                "成分有方法记录不等于这条值用了该方法")
    if "not_provided" in statuses or statuses <= {"None"}:
        searched = (method_evidence or {}).get("searchedLocationCount")
        return ("not_found",
                "当前已检查的记录尚未取得足够的方法证据"
                + (f"（已查 {searched} 处位置，未发现）" if searched else ""))
    if statuses:
        return "unknown", f"方法状态未归类：{sorted(statuses)}"
    return "unknown", "该组没有可判定方法状态的记录"


def _blocking(concept: str, unit: str, basis: str, method: str,
              present: List[str]) -> List[str]:
    gaps: List[str] = []
    if concept != "same":
        gaps.append("成分概念未对齐：需要原表定义/表头/脚注确认口径")
    if unit != "convertible":
        gaps.append("单位不可直接换算：需要明确换算依据与有效位规则")
    if basis != "aligned":
        gaps.append("计量基准未对应：可食部/废弃率处理方式需先建立对应关系")
    if method != "bound_to_observation":
        gaps.append("方法未绑定到具体观察：需要逐条方法证据")
    if len(present) < 3:
        gaps.append(f"只有 {len(present)} 个来源提供该成分")
    if not gaps:
        gaps.append("无阻断项")
    return gaps


def build_comparison(db_path: Path,
                     method_evidence: Optional[Dict] = None) -> Dict:
    groups = []
    for group in CONCEPT_GROUPS:
        evidence = concept_evidence(db_path, group)
        groups.append(assess_group(group, evidence, method_evidence))
    return {
        "generatedFrom": str(db_path),
        "groups": groups,
        "summary": {
            "total": len(groups),
            "conceptSame": sum(1 for g in groups
                               if g["layers"]["concept"]["verdict"] == "same"),
            "unitConvertible": sum(1 for g in groups
                                   if g["layers"]["unit"]["verdict"] == "convertible"),
            "basisAligned": sum(1 for g in groups
                                if g["layers"]["basis"]["verdict"] == "aligned"),
            "methodBound": sum(1 for g in groups
                               if g["layers"]["method"]["verdict"] == "bound_to_observation"),
            "sideBySideAllowed": sum(
                1 for g in groups if g["layers"]["usage"]["sideBySideEvidence"]),
            "sameFoodReconciliation": 0,
            "quantitativeAllowed": 0,
            "imputationAllowed": 0,
        },
    }
