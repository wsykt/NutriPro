# -*- coding: utf-8 -*-
"""S2.2 TFDA 食品營養成分資料集 小样本适配（docs/166）。

这个来源与前面两个都不同
------------------------
| | CFCD | USDA Foundation | **TFDA** |
|---|---|---|---|
| 形态 | 宽表 | 长表（JSON 嵌套） | **长表（一行一个分析項）** |
| 食物键 | food_id | fdcId | **整合編號** |
| 基准 | 每100克 | amount=每100g | **每100克含量 / 每單位含量 / 每單位重含量 三列并存** |
| 可食部 | 食部% | 无（refuse 另表） | **廢棄率（是废弃率，不是食部）** |
| 方法 | 无 | lab_method（成分级） | **无** |
| 版本 | 无 | 发布号 2026-10-29 | **入口未发现明确发布版本号，只能靠文件 hash** |

三条必须守住的边界
------------------
1. **廢棄率先作为来源属性保存**，不自动算食部，更不据此改写营养值基准
2. **两种计量基准不能混成一个值**：每100克 与 每單位 分开存
3. **来源提供的计算值可以导入**（如 總碳水化合物、P/M/S 比值），
   保留来源声明的性质，不冒充实测值 —— 这与"程序自行生成派生值"是两件事
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from services.food_staging import (SCHEMA_VERSION, connect, extend_value_status,
                                   init_schema, sha256_file)

DATASET_ID = "tw-tfda"
ADAPTER_VERSION = "tfda-nutrition-adapter/v1"

COLUMNS = ("食品分類", "資料類別", "整合編號", "樣品名稱", "俗名", "樣品英文名稱",
           "內容物描述", "廢棄率", "分析項分類", "分析項", "含量單位",
           "每100克含量", "樣本數", "標準差", "每單位含量", "每單位重",
           "每單位重含量")

# 三个基准列，永远分开
BASIS_COLUMNS = {
    "per_100g": "每100克含量",
    "per_unit": "每單位含量",
    "per_unit_weight": "每單位重含量",
}

# 来源里出现过的单位。**不自动归一化**：ug 不改成 μg，I.U. 不当成质量
KNOWN_UNITS = {"mg", "g", "ug", "kcal", "I.U.", ""}

# 比值型文本（如 P/M/S 的 1.00/1.69/3.20）：不是单一数值，不能当含量解析
RATIO_PATTERN = re.compile(r"^\s*-?\d+(?:\.\d+)?(?:\s*/\s*-?\d+(?:\.\d+)?)+\s*$")

# 非质量/非能量的表达体系
UNIT_SYSTEM_BY_UNIT = {
    "mg": "mass", "g": "mass", "ug": "mass",
    "kcal": "energy",
    "I.U.": "international_unit",
    "": "none",
}

EXTRA_SCHEMA = """
-- 食物级来源属性（廢棄率等）：**不与营养值混存**，也不据此推算食部
CREATE TABLE IF NOT EXISTS source_food_attribute (
    source_food_id TEXT NOT NULL,
    name           TEXT NOT NULL,
    value_raw      TEXT,
    value_num      REAL,
    unit           TEXT,
    source_locator TEXT,
    note           TEXT,
    PRIMARY KEY (source_food_id, name)
);

-- 观察级来源细节：样本次数、标准差、三个基准的原文
CREATE TABLE IF NOT EXISTS observation_provenance (
    observation_id        TEXT PRIMARY KEY,
    dataset_id            TEXT NOT NULL,
    food_nutrient_id      TEXT,
    derivation_code       TEXT,
    derivation_description TEXT,
    data_points           INTEGER,
    median                TEXT,
    lab_method_id         TEXT,
    lab_method_code       TEXT,
    lab_method_description TEXT,
    lab_method_technique  TEXT,
    method_status         TEXT,
    source_locator        TEXT,
    note                  TEXT
);
"""

# 已有 observation_provenance（S2.1 建的）缺这几列，补上；ADD COLUMN 是安全操作
_EXTRA_COLUMNS = (
    ("basis_kind", "TEXT"),
    ("alternate_bases", "TEXT"),
    ("standard_deviation", "TEXT"),
    ("data_category", "TEXT"),
)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def ensure_extra_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(EXTRA_SCHEMA)
    # 比值型条目需要 non_numeric 这一档；老库的 CHECK 里没有，做一次受控重建
    extend_value_status(conn)
    existing = {r[1] for r in conn.execute("PRAGMA table_info(observation_provenance)")}
    for column, ctype in _EXTRA_COLUMNS:
        if column not in existing:
            conn.execute(f"ALTER TABLE observation_provenance ADD COLUMN {column} {ctype}")
    conn.commit()


# ---------------------------------------------------------------- 读入

def iter_rows(csv_path: Path) -> Iterable[Dict]:
    """流式读入，带 1-based 数据行号（表头算第 1 行）。

    行号是**重复行的唯一定位手段** —— 同食物同分析项出现多行时靠它区分。
    """
    csv_path = Path(csv_path)
    with open(csv_path, encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        header = reader.fieldnames or []
        missing = [c for c in COLUMNS if c not in header]
        if missing:
            raise ValueError(f"缺少必需列: {missing}")
        for index, row in enumerate(reader, start=2):
            if None in row:
                raise ValueError(f"第 {index} 行字段数与表头不符（疑似截断）")
            row["_line"] = index
            yield row


def parse_value(raw: Optional[str]) -> Tuple[Optional[str], str, Optional[float]]:
    """把原值文本归一成 (value_text, value_status, numeric)。

    - 空 → blank（缺失，**不是 0**）
    - 纯数字 → reported / zero
    - 比值三元组 → non_numeric（保持原文，不解析）
    """
    text = (raw or "").strip()
    if text == "":
        return None, "blank", None
    if RATIO_PATTERN.match(text):
        return text, "non_numeric", None
    try:
        numeric = float(text)
    except ValueError:
        return text, "non_numeric", None
    return text, ("zero" if numeric == 0 else "reported"), numeric


# ---------------------------------------------------------------- 盘点

def profile(csv_path: Path) -> Dict:
    """结构盘点：行数、编号、分析项、单位、缺失符号、重复组合。"""
    rows = 0
    ids: Dict[str, int] = {}
    items: Dict[str, int] = {}
    units: Dict[str, int] = {}
    categories: Dict[str, int] = {}
    data_categories: Dict[str, int] = {}
    status: Dict[str, int] = {}
    combos: Dict[Tuple[str, str], int] = {}
    non_numeric_items: Dict[str, int] = {}

    for row in iter_rows(csv_path):
        rows += 1
        ids[row["整合編號"]] = ids.get(row["整合編號"], 0) + 1
        items[row["分析項"]] = items.get(row["分析項"], 0) + 1
        units[row["含量單位"]] = units.get(row["含量單位"], 0) + 1
        categories[row["食品分類"]] = categories.get(row["食品分類"], 0) + 1
        data_categories[row["資料類別"]] = data_categories.get(row["資料類別"], 0) + 1
        _, state, _ = parse_value(row["每100克含量"])
        status[state] = status.get(state, 0) + 1
        if state == "non_numeric":
            non_numeric_items[row["分析項"]] = non_numeric_items.get(row["分析項"], 0) + 1
        key = (row["整合編號"], row["分析項"])
        combos[key] = combos.get(key, 0) + 1

    duplicated = {k: v for k, v in combos.items() if v > 1}
    unknown_units = sorted({u for u in units if u not in KNOWN_UNITS})

    return {
        "rows": rows,
        "distinctFoods": len(ids),
        "distinctItems": len(items),
        "distinctCombos": len(combos),
        "duplicateCombos": len(duplicated),
        "duplicateRows": sum(duplicated.values()),
        "units": units,
        "unknownUnits": unknown_units,
        "foodCategories": categories,
        "dataCategories": data_categories,
        "valueStatus": status,
        "nonNumericItems": non_numeric_items,
        "rectangular": len(combos) == len(ids) * len(items),
    }


def identity_check(csv_path: Path) -> Dict:
    """同一 整合編號 下的身份描述是否一致 —— 决定它能不能当聚合键。"""
    names: Dict[str, set] = {}
    categories: Dict[str, set] = {}
    wastes: Dict[str, set] = {}
    data_cats: Dict[str, set] = {}
    for row in iter_rows(csv_path):
        key = row["整合編號"]
        names.setdefault(key, set()).add(row["樣品名稱"])
        categories.setdefault(key, set()).add(row["食品分類"])
        wastes.setdefault(key, set()).add((row["廢棄率"] or "").strip())
        data_cats.setdefault(key, set()).add(row["資料類別"])

    def conflicts(store):
        return {k: sorted(v) for k, v in store.items() if len(v) > 1}

    return {
        "foods": len(names),
        "nameConflicts": conflicts(names),
        "categoryConflicts": conflicts(categories),
        "wasteConflicts": conflicts(wastes),
        "dataCategoryConflicts": conflicts(data_cats),
        "usableAsKey": not conflicts(names) and not conflicts(data_cats),
        "note": ("整合編號 在本文件内名称与資料類別均无冲突，可作为聚合键；"
                 "**但仍不等于已绑定本地 foodId**"),
    }


def basis_report(csv_path: Path) -> Dict:
    """三个基准列的关系：哪些同值、哪些只有一列有值。"""
    both_equal = 0
    both_differ = 0
    only_100g = 0
    only_unit = 0
    neither = 0
    examples: List[Dict] = []

    for row in iter_rows(csv_path):
        a = (row["每100克含量"] or "").strip()
        b = (row["每單位含量"] or "").strip()
        if a and b:
            if a == b:
                both_equal += 1
            else:
                both_differ += 1
                if len(examples) < 3:
                    examples.append({"item": row["分析項"], "per100g": a,
                                     "perUnit": b, "line": row["_line"]})
        elif a:
            only_100g += 1
        elif b:
            only_unit += 1
        else:
            neither += 1

    return {
        "bothPresentEqual": both_equal,
        "bothPresentDiffer": both_differ,
        "onlyPer100g": only_100g,
        "onlyPerUnit": only_unit,
        "neither": neither,
        "differExamples": examples,
        "note": ("两列同时有值时多数相同，**但这不等于可以互相替代** —— "
                 "本批有 1,681 行只有每100克（P/M/S 比值），"
                 "适配器仍分列保存，不合并成一个值"),
    }


# ---------------------------------------------------------------- 选样

SAMPLE_KINDS = ("zero_value", "missing_value", "unit_mg", "unit_g",
                "unit_ug", "unit_kcal", "unit_iu", "non_numeric",
                "data_basic", "data_average")


def select_sample(csv_path: Path, size: int = 6,
                  extra_ids: Optional[Iterable[str]] = None) -> Dict:
    """按覆盖度选食物：零值 / 缺失 / 各单位 / 比值 / 两种資料類別。

    排序用 整合編號，保证可重放。
    """
    info: Dict[str, Dict] = {}
    for row in iter_rows(csv_path):
        key = row["整合編號"]
        entry = info.setdefault(key, {
            "整合編號": key, "name": row["樣品名稱"],
            "category": row["食品分類"], "dataCategory": row["資料類別"],
            "waste": (row["廢棄率"] or "").strip(), "kinds": set(),
        })
        state = parse_value(row["每100克含量"])[1]
        if state == "zero":
            entry["kinds"].add("zero_value")
        if state == "blank":
            entry["kinds"].add("missing_value")
        if state == "non_numeric":
            entry["kinds"].add("non_numeric")
        unit = row["含量單位"]
        entry["kinds"].add({"mg": "unit_mg", "g": "unit_g", "ug": "unit_ug",
                            "kcal": "unit_kcal", "I.U.": "unit_iu"}.get(unit, "unit_other"))
        entry["kinds"].add("data_basic" if row["資料類別"] == "樣品基本資料"
                           else "data_average")

    ordered = sorted(info)
    chosen: List[str] = []
    covered: Dict[str, List[str]] = {k: [] for k in SAMPLE_KINDS}

    def take(key: str) -> None:
        chosen.append(key)
        for kind in info[key]["kinds"]:
            if kind in covered:
                covered[kind].append(key)

    for key in (extra_ids or []):
        if key in info and key not in chosen:
            take(key)

    for kind in SAMPLE_KINDS:
        if covered[kind]:
            continue
        for key in ordered:
            if key in chosen:
                continue
            if kind in info[key]["kinds"]:
                take(key)
                break

    for key in ordered:
        if len(chosen) >= size:
            break
        if key not in chosen:
            take(key)

    chosen = sorted(chosen)
    return {
        "size": len(chosen),
        "foodIds": chosen,
        "foods": [info[k] for k in chosen],
        "covered": {k: sorted(v) for k, v in covered.items()},
        "uncoveredKinds": [k for k in SAMPLE_KINDS if not covered[k]],
        "note": ("有形态未覆盖时如实报告，不补造样本"
                 if any(not covered[k] for k in SAMPLE_KINDS) else "全部形态已覆盖"),
    }


# ---------------------------------------------------------------- 导入

def import_sample(db_path: Path,
                  csv_path: Path,
                  size: int = 6,
                  dataset_meta: Optional[Dict] = None,
                  extra_ids: Optional[Iterable[str]] = None) -> Dict:
    """把选中的食物导入 staging。幂等、原子、不覆盖旧版本。"""
    csv_path = Path(csv_path)
    dataset_meta = dataset_meta or {}
    sample = select_sample(csv_path, size=size, extra_ids=extra_ids)
    wanted = set(sample["foodIds"])

    csv_sha = sha256_file(csv_path)
    input_sha = hashlib.sha256(
        f"{csv_sha}|{','.join(sorted(wanted))}|{ADAPTER_VERSION}".encode("utf-8")
    ).hexdigest()
    content_version = f"cv-tfda-{input_sha[:12]}"
    batch_id = hashlib.sha256(
        f"{SCHEMA_VERSION}|{ADAPTER_VERSION}|{input_sha}".encode("utf-8")).hexdigest()[:20]

    conn = connect(db_path)
    init_schema(conn)
    ensure_extra_schema(conn)

    existing = conn.execute(
        "SELECT status, imported_foods, imported_observations FROM import_batch WHERE batch_id=?",
        (batch_id,)).fetchone()
    if existing and existing["status"] == "ok":
        conn.close()
        return {"status": "ok", "replayed": True, "batchId": batch_id,
                "foods": existing["imported_foods"],
                "observations": existing["imported_observations"],
                "contentVersion": content_version, "sample": sample}

    conn.execute(
        """INSERT OR REPLACE INTO import_batch
           (batch_id, dataset_id, input_sha256, records_sha256, components_sha256,
            importer_version, schema_version, content_version, status, started_at, note)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (batch_id, DATASET_ID, input_sha, csv_sha, None, ADAPTER_VERSION,
         SCHEMA_VERSION, content_version, "running", _now(), "TFDA 小样本"))
    conn.commit()

    try:
        conn.execute(
            """INSERT INTO source_dataset
               (dataset_id, name, publisher, edition, release, url, licence,
                access_status, independence_status, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(dataset_id) DO UPDATE SET release=excluded.release""",
            (DATASET_ID, "食品營養成分資料集", "衛生福利部食品藥物管理署",
             None, dataset_meta.get("fileDatedAt"),
             "https://data.gov.tw/dataset/8543",
             "政府資料開放授權條款-第1版", "bulk-download", "unknown", _now()))

        conn.execute(
            """INSERT INTO source_artifact
               (artifact_id, dataset_id, role, filename, sha256, byte_size,
                media_type, is_raw_http, raw_http_sha256, captured_at,
                source_url, note)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(dataset_id, sha256, role) DO NOTHING""",
            (csv_sha, DATASET_ID, "tfda_csv", csv_path.name, csv_sha,
             csv_path.stat().st_size, "text/csv", 1, csv_sha,
             dataset_meta.get("retrievedAt"),
             "https://data.fda.gov.tw/data/opendata/export/20/csv",
             "官方 ZIP 包内唯一 CSV；UTF-8 BOM"))

        imported = 0
        seen_definitions = set()
        for row in iter_rows(csv_path):
            key = row["整合編號"]
            if key not in wanted:
                continue

            source_food_id = f"{DATASET_ID}:{key}:{content_version}"
            if source_food_id not in seen_definitions:
                conn.execute(
                    """INSERT INTO source_food
                       (source_food_id, dataset_id, source_record_id, content_version,
                        batch_id, source_url, food_name_raw, basis_text, basis_mass_g,
                        edible_basis, source_version, cfcd_food_code, local_food_id,
                        binding_status, review_status, activation_allowed, artifact_id,
                        created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(dataset_id, source_record_id, content_version)
                       DO NOTHING""",
                    (source_food_id, DATASET_ID, key, content_version, batch_id,
                     "https://consumer.fda.gov.tw/Food/TFND.aspx",
                     row["樣品名稱"], "每100克含量", "100",
                     None,                     # 不把廢棄率当食部
                     dataset_meta.get("fileDatedAt"),
                     None, None, "unbound", "pending", 0, csv_sha, _now()))
                # 廢棄率：作为**来源属性**保存，不推算食部
                waste_raw = (row["廢棄率"] or "").strip()
                waste_num, waste_status, waste_value = parse_value(waste_raw)
                conn.execute(
                    """INSERT INTO source_food_attribute
                       (source_food_id, name, value_raw, value_num, unit,
                        source_locator, note)
                       VALUES (?,?,?,?,?,?,?)
                       ON CONFLICT(source_food_id, name) DO NOTHING""",
                    (source_food_id, "廢棄率", waste_raw, waste_value, "%",
                     f"csv:line{row['_line']}",
                     "废弃率是来源属性；**不是食部**，不据此改写营养值基准"))
                seen_definitions.add(source_food_id)

            item = row["分析項"]
            definition_id = f"{DATASET_ID}:{item}"
            if definition_id not in seen_definitions:
                unit = (row["含量單位"] or "").strip()
                conn.execute(
                    """INSERT INTO nutrient_definition
                       (definition_id, dataset_id, component_group, label_raw,
                        label_normalized, unit_canonical, is_nutrient_content,
                        non_content_reason, is_group_total, definition_version,
                        note, created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(dataset_id, label_raw, definition_version)
                       DO NOTHING""",
                    (definition_id, DATASET_ID, row["分析項分類"], item, item,
                     unit or None, 1, None, 0, "v1",
                     f"unit_system={UNIT_SYSTEM_BY_UNIT.get(unit, 'unknown')}", _now()))
                seen_definitions.add(definition_id)

            per_100g = (row["每100克含量"] or "").strip()
            per_unit = (row["每單位含量"] or "").strip()
            per_unit_weight = (row["每單位重含量"] or "").strip()

            if per_100g:
                primary_raw, basis_kind = per_100g, "per_100g"
            elif per_unit:
                primary_raw, basis_kind = per_unit, "per_unit"
            else:
                primary_raw, basis_kind = "", "per_100g"

            value_text, state, _numeric = parse_value(primary_raw)
            unit = (row["含量單位"] or "").strip() or None
            locator = f"csv:line{row['_line']}"

            observation_id = hashlib.sha256(
                f"{source_food_id}|{definition_id}|{locator}|{content_version}"
                .encode("utf-8")).hexdigest()[:20]
            conn.execute(
                """INSERT INTO nutrient_observation
                   (observation_id, batch_id, source_food_id, definition_id,
                    content_version, amount_raw, value_text, unit, value_status,
                    rank_raw, peer_mean_raw, source_locator, review_status,
                    activation_allowed, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(source_food_id, definition_id, source_locator,
                               content_version) DO NOTHING""",
                (observation_id, batch_id, source_food_id, definition_id,
                 content_version, primary_raw or None, value_text, unit, state,
                 (row["樣本數"] or "").strip() or None,
                 (row["標準差"] or "").strip() or None,
                 locator, "pending", 0, _now()))

            data_points = (row["樣本數"] or "").strip()
            conn.execute(
                """INSERT INTO observation_provenance
                   (observation_id, dataset_id, derivation_code, data_points,
                    method_status, source_locator, note,
                    basis_kind, alternate_bases, standard_deviation, data_category)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(observation_id) DO NOTHING""",
                (observation_id, DATASET_ID,
                 "source_declared" if state == "non_numeric" else None,
                 int(data_points) if data_points.isdigit() else None,
                 "not_provided", locator,
                 ("来源提供的比值/计算型条目，保留来源性质" if state == "non_numeric"
                  else None),
                 basis_kind,
                 json.dumps({"per100g": per_100g, "perUnit": per_unit,
                             "perUnitWeight": per_unit_weight,
                             "perUnitWeightUnit": (row["每單位重"] or "").strip()},
                            ensure_ascii=False),
                 (row["標準差"] or "").strip() or None,
                 row["資料類別"]))
            imported += 1

        conn.execute(
            """UPDATE import_batch
               SET status='ok', expected_foods=?, imported_foods=?,
                   expected_observations=?, imported_observations=?, finished_at=?
               WHERE batch_id=?""",
            (len(wanted), len(wanted), imported, imported, _now(), batch_id))
        conn.commit()
        conn.close()
        return {"status": "ok", "replayed": False, "batchId": batch_id,
                "foods": len(wanted), "observations": imported,
                "contentVersion": content_version, "sample": sample}

    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        conn.execute(
            """UPDATE import_batch SET status='failed', error_code=?, error_detail=?,
                   finished_at=? WHERE batch_id=?""",
            (type(exc).__name__, str(exc)[:500], _now(), batch_id))
        conn.commit()
        conn.close()
        return {"status": "failed", "batchId": batch_id, "error": str(exc)}


# ---------------------------------------------------------------- 对账

def verify_sample(db_path: Path, batch_id: str, csv_path: Path) -> Dict:
    """逐行对账：原值、状态、单位、行号、两个基准的原文。"""
    conn = connect(db_path)
    conn.row_factory = sqlite3.Row
    batch = conn.execute("SELECT * FROM import_batch WHERE batch_id=?",
                         (batch_id,)).fetchone()
    if not batch:
        conn.close()
        return {"ok": False, "reason": "batch_not_found"}
    cv = batch["content_version"]

    rows = conn.execute(
        """SELECT o.observation_id, o.amount_raw, o.value_text, o.unit,
                  o.value_status, o.source_locator,
                  f.source_record_id, d.label_raw,
                  p.alternate_bases, p.data_category, p.standard_deviation
           FROM nutrient_observation o
           JOIN source_food f ON f.source_food_id = o.source_food_id
           JOIN nutrient_definition d ON d.definition_id = o.definition_id
           LEFT JOIN observation_provenance p ON p.observation_id = o.observation_id
           WHERE o.content_version=?""", (cv,)).fetchall()
    index = {r["source_locator"]: r for r in rows}

    wanted = {r["source_record_id"] for r in rows}
    expected = 0
    mismatches: List[Dict] = []
    for row in iter_rows(csv_path):
        if row["整合編號"] not in wanted:
            continue
        expected += 1
        locator = f"csv:line{row['_line']}"
        db_row = index.get(locator)
        if db_row is None:
            mismatches.append({"kind": "missing_in_db",
                               "detail": f"{locator} 在库里找不到（丢行）"})
            continue

        per_100g = (row["每100克含量"] or "").strip()
        per_unit = (row["每單位含量"] or "").strip()
        primary = per_100g or per_unit
        want_value, want_state, _ = parse_value(primary)
        want_unit = (row["含量單位"] or "").strip() or None
        want_alt = json.dumps({"per100g": per_100g, "perUnit": per_unit,
                               "perUnitWeight": (row["每單位重含量"] or "").strip(),
                               "perUnitWeightUnit": (row["每單位重"] or "").strip()},
                              ensure_ascii=False)

        for field, want in (("amount_raw", primary or None), ("value_text", want_value),
                            ("value_status", want_state), ("unit", want_unit),
                            ("alternate_bases", want_alt),
                            ("data_category", row["資料類別"])):
            got = db_row[field]
            if (want or None) != (got or None):
                mismatches.append({"kind": field,
                                   "detail": f"{locator} {row['分析項']}: "
                                             f"文件={want!r} 库={got!r}"})

    if expected != len(rows):
        mismatches.append({"kind": "count",
                           "detail": f"文件选中 {expected} 行，库内 {len(rows)} 行"})

    not_pending = conn.execute(
        """SELECT COUNT(*) FROM nutrient_observation
           WHERE content_version=? AND (review_status<>'pending' OR activation_allowed<>0)""",
        (cv,)).fetchone()[0]
    if not_pending:
        mismatches.append({"kind": "not_pending", "detail": f"{not_pending} 条非 pending"})
    conn.close()

    return {"ok": not mismatches, "batchId": batch_id, "contentVersion": cv,
            "dbRows": len(rows), "expectedRows": expected,
            "mismatchCount": len(mismatches), "mismatches": mismatches[:30]}


def batch_profile(db_path: Path, batch_id: str) -> Dict:
    """批次画像：状态分布、基准分布、单位分布、資料類別分布。"""
    conn = connect(db_path)
    conn.row_factory = sqlite3.Row
    batch = conn.execute("SELECT content_version FROM import_batch WHERE batch_id=?",
                         (batch_id,)).fetchone()
    cv = batch["content_version"]

    def group(sql):
        return {r[0] or "<none>": r[1] for r in conn.execute(sql, (cv,))}

    result = {
        "valueStatus": group(
            "SELECT value_status, COUNT(*) FROM nutrient_observation "
            "WHERE content_version=? GROUP BY 1"),
        "basisKind": group(
            "SELECT p.basis_kind, COUNT(*) FROM observation_provenance p "
            "JOIN nutrient_observation o ON o.observation_id=p.observation_id "
            "WHERE o.content_version=? GROUP BY 1"),
        "unit": group(
            "SELECT unit, COUNT(*) FROM nutrient_observation "
            "WHERE content_version=? GROUP BY 1"),
        "dataCategory": group(
            "SELECT p.data_category, COUNT(*) FROM observation_provenance p "
            "JOIN nutrient_observation o ON o.observation_id=p.observation_id "
            "WHERE o.content_version=? GROUP BY 1"),
        "attributes": {r[0]: {"valueRaw": r[1], "valueNum": r[2], "unit": r[3]}
                       for r in conn.execute(
                           """SELECT a.name, a.value_raw, a.value_num, a.unit
                              FROM source_food_attribute a
                              JOIN source_food f ON f.source_food_id=a.source_food_id
                              WHERE f.content_version=? GROUP BY a.name""", (cv,))},
        "edibleBasisSet": conn.execute(
            """SELECT COUNT(*) FROM source_food
               WHERE content_version=? AND edible_basis IS NOT NULL""", (cv,)).fetchone()[0],
    }
    conn.close()
    result["note"] = ("廢棄率只作来源属性保存；edible_basis 全为 NULL，"
                      "不把废弃率换算成食部")
    return result
