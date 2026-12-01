# -*- coding: utf-8 -*-
"""S2.1 USDA Foundation 小样本适配（docs/165）。

数据源选择（基于实际盘点，不是预设）
------------------------------------
2026-10 的 **CSV 包不自足**：没有 `food.csv`、没有 `food_nutrient.csv`，
`sub_sample_result.food_nutrient_id` 在包内解析不到 `fdc_id`，也就拿不到食物名称。

同版本 **JSON 自足**：`FoundationFoods` 里每个食物自带 `description` / `dataType` /
`foodNutrients`，每条含 `id` / `nutrient` / `amount` / `dataPoints` / `foodNutrientDerivation`。

所以：**JSON 作主数据源，CSV 补每条观察的实验室方法**，两者以
`foodNutrient.id == sub_sample_result.food_nutrient_id` 关联。

两条不能想当然的地方
--------------------
1. **不预设包内 `food` 行都属于 Foundation** —— 先统计 `dataType` 实际分布再筛。
2. **不预设能找到纤维三项共存样本** —— 找到就验，没有就如实报"未发现"。

方法判定
--------
- `foodNutrientDerivation.code` 是**外键解析后的 code**（A / AS / NC），不是 `derivation_id`
- `code=A` 只表示"分析获得"，**不等于**已确定具体实验方法
- 只有 CSV 里该 `food_nutrient_id` 的 `lab_method_id` **唯一**时，才算方法名可知；
  多个方法并存时记为"多方法"，可比性仍为 unknown
"""

from __future__ import annotations

import csv
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from services.food_mapping import fiber_guard
from services.food_staging import (
    SCHEMA_VERSION,
    connect,
    init_schema,
    sha256_file,
)

DATASET_ID = "us-usda-fdc"
ADAPTER_VERSION = "usda-foundation-adapter/v2"
EXPECTED_DATA_TYPE = "Foundation"

# 小样本要覆盖的形态
COVERAGE_KEYS = ("derivation_A", "derivation_AS", "derivation_NC",
                 "zero_value", "fiber_coexistence", "missing_target")

# 目标成分：用于判断"缺失"（缺失是不出现，不是 0）
TARGET_NUTRIENTS = ("Energy", "Protein", "Total lipid (fat)",
                    "Carbohydrate, by difference", "Fiber, total dietary",
                    "Calcium, Ca", "Iron, Fe")

FIBER_NAMES = {
    "Fiber, total dietary": "dietary_fiber_total",
    "Fiber, soluble": "dietary_fiber_soluble",
    "Fiber, insoluble": "dietary_fiber_insoluble",
}

EXTRA_SCHEMA = """
-- 外部编码（NDB / TFDA 整合編號 …）：不能塞进 cfcd_food_code，那是另一个体系
CREATE TABLE IF NOT EXISTS source_food_external_id (
    source_food_id TEXT NOT NULL,
    scheme         TEXT NOT NULL,
    value          TEXT NOT NULL,
    PRIMARY KEY (source_food_id, scheme)
);

-- 每条观察的来源细节：derivation、dataPoints、实验室方法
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
    method_status         TEXT,   -- single / multiple / none
    source_locator        TEXT,
    note                  TEXT
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def ensure_extra_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(EXTRA_SCHEMA)
    conn.commit()


# ---------------------------------------------------------------- 读入与统计

def load_foods(json_path: Path) -> List[Dict]:
    data = json.loads(Path(json_path).read_text(encoding="utf-8"))
    foods = data.get("FoundationFoods")
    if not isinstance(foods, list) or not foods:
        raise ValueError("JSON 里没有 FoundationFoods 数组")
    return foods


def data_type_audit(foods: Iterable[Dict],
                    expected: str = EXPECTED_DATA_TYPE) -> Dict:
    """先统计实际 data_type，再决定筛什么 —— 不预设全部都是 Foundation。"""
    counts: Dict[str, int] = {}
    kept, rejected = [], []
    for food in foods:
        dtype = (food.get("dataType") or "<missing>")
        counts[dtype] = counts.get(dtype, 0) + 1
        (kept if dtype == expected else rejected).append(food.get("fdcId"))
    return {
        "expected": expected,
        "counts": counts,
        "kept": len(kept),
        "rejected": len(rejected),
        "rejectedIds": rejected[:20],
        "allMatch": set(counts) == {expected},
    }


def load_lab_methods(csv_dir: Path) -> Tuple[Dict[str, Dict], Dict[str, List[str]]]:
    """读 lab_method.csv 与 lab_method_nutrient.csv，得到**成分级**方法记录。

    为什么不是值级
    --------------
    已检查的事实：本批 CSV 的 `sub_sample_result.food_nutrient_id`
    （147,720 行 / 147,720 个不同值）**无法直接关联**本批 JSON 的
    `foodNutrient.id`（22,138 个），两者交集为 0。

    **但这不足以断定"它是行 ID 而不是外键"** —— 也可能涉及样本层与汇总层的区别、
    导出范围不同、或版本差异。原因仍需要关系说明支持。

    能确认的只有一句：**当前已检查的文件与关联路径，尚未建立
    「具体观察值 → 实验方法」的可靠绑定。**

    因此只做**成分级**：这个成分有哪些方法记录（往往不止一个）。
    这不等于"这条值用了该方法"。
    """
    csv_dir = Path(csv_dir)
    methods: Dict[str, Dict] = {}
    path = csv_dir / "lab_method.csv"
    if path.exists():
        with open(path, encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                methods[row["id"]] = {
                    "description": row.get("description"),
                    "technique": row.get("technique"),
                }

    by_nutrient: Dict[str, set] = {}
    link_path = csv_dir / "lab_method_nutrient.csv"
    if link_path.exists():
        with open(link_path, encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                nid = row.get("nutrient_id")
                mid = row.get("lab_method_id")
                if nid and mid:
                    by_nutrient.setdefault(str(nid), set()).add(mid)

    return methods, {k: sorted(v) for k, v in by_nutrient.items()}


def load_lab_method_codes(csv_dir: Path) -> Dict[str, List[str]]:
    """lab_method_id → 方法代码集合（lab_method_code.csv）。"""
    path = Path(csv_dir) / "lab_method_code.csv"
    out: Dict[str, List[str]] = {}
    if not path.exists():
        return out
    with open(path, encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            out.setdefault(row["lab_method_id"], []).append(row.get("code"))
    return {k: sorted(v) for k, v in out.items()}


# ---------------------------------------------------------------- 小样本选择

def food_flags(food: Dict) -> Dict[str, bool]:
    """这条食物覆盖了哪些形态。"""
    codes = set()
    has_zero = False
    present = set()
    fiber = set()
    for fn in food.get("foodNutrients") or []:
        nutrient = fn.get("nutrient") or {}
        name = nutrient.get("name")
        present.add(name)
        code = (fn.get("foodNutrientDerivation") or {}).get("code")
        if code:
            codes.add(code)
        if fn.get("amount") == 0:
            has_zero = True
        if name in FIBER_NAMES:
            fiber.add(FIBER_NAMES[name])

    return {
        "derivation_A": "A" in codes,
        "derivation_AS": "AS" in codes,
        "derivation_NC": "NC" in codes,
        "zero_value": has_zero,
        "fiber_coexistence": {"dietary_fiber_total", "dietary_fiber_soluble",
                              "dietary_fiber_insoluble"} <= fiber,
        "missing_target": any(t not in present for t in TARGET_NUTRIENTS),
    }


def select_sample(foods: List[Dict], size: int = 8,
                  extra_ids: Optional[Iterable[int]] = None) -> Dict:
    """按覆盖度贪心选样，选不满就如实报告缺哪一类。

    排序用 fdcId，保证同样输入选出同样样本（可重放）。
    `extra_ids` 用于显式纳入"已知有某种特征"的食物（例如总量与分项之和不一致的那条），
    不用随机撞运气。
    """
    ordered = sorted(foods, key=lambda f: int(f.get("fdcId") or 0))
    flags = {int(f["fdcId"]): food_flags(f) for f in ordered}

    chosen: List[Dict] = []
    covered: Dict[str, List[int]] = {k: [] for k in COVERAGE_KEYS}
    chosen_ids: set = set()

    # 第零轮：显式指定的必选
    for fid in (extra_ids or []):
        food = next((f for f in ordered if int(f["fdcId"]) == int(fid)), None)
        if food is None:
            continue
        chosen.append(food)
        chosen_ids.add(int(fid))
        for key in COVERAGE_KEYS:
            if flags[int(fid)][key]:
                covered[key].append(int(fid))

    # 第一轮：每类形态各挑一个。
    # 一个食物可能同时覆盖多类 —— 选中时要把**它覆盖的所有类**都记上，
    # 否则会误报"某类未覆盖"（真实样本里就有三项纤维同在一只食物上的情况）。
    for key in COVERAGE_KEYS:
        if covered[key]:
            continue
        for food in ordered:
            fid = int(food["fdcId"])
            if fid in chosen_ids:
                continue
            if flags[fid][key]:
                chosen.append(food)
                chosen_ids.add(fid)
                for other in COVERAGE_KEYS:
                    if flags[fid][other]:
                        covered[other].append(fid)
                break

    # 第二轮：补足数量
    for food in ordered:
        if len(chosen) >= size:
            break
        fid = int(food["fdcId"])
        if fid in chosen_ids:
            continue
        chosen.append(food)
        chosen_ids.add(fid)
        for key in COVERAGE_KEYS:
            if flags[fid][key]:
                covered[key].append(fid)

    chosen.sort(key=lambda f: int(f["fdcId"]))
    missing_coverage = [k for k in COVERAGE_KEYS if not covered[k]]
    return {
        "size": len(chosen),
        "fdcIds": [int(f["fdcId"]) for f in chosen],
        "covered": {k: sorted(v) for k, v in covered.items()},
        "uncoveredKinds": missing_coverage,
        "note": ("有形态未覆盖时如实报告，不用合成数据凑"
                 if missing_coverage else "六类形态均已覆盖"),
        "foods": chosen,
    }


# ---------------------------------------------------------------- 导入

def _method_for(nutrient_id: str,
                methods: Dict[str, Dict],
                by_nutrient: Dict[str, List[str]],
                codes: Dict[str, List[str]]) -> Dict:
    """这条观察能确定方法吗？

    结论只有三种：
    - `none`：该成分没有任何方法记录
    - `nutrient_level_only`：该成分有方法记录，但**无法绑定到这条数值**
    - `nutrient_level_single_candidate`：全包内该成分只有唯一方法记录。
      **只是候选唯一，仍不等于这条值用了它** —— 名字里带 candidate 就是为了防止下游误读成"已确定"。

    **不会返回"已确定方法"** —— 值级绑定在当前文件里尚未建立。
    """
    ids = by_nutrient.get(str(nutrient_id)) or []
    if not ids:
        return {"status": "none", "methodId": None, "description": None,
                "technique": None, "code": None, "candidates": 0}

    descriptions = [(methods.get(i) or {}).get("description") or i for i in ids]
    techniques = {(methods.get(i) or {}).get("technique") for i in ids}
    code_list = codes.get(ids[0]) or []
    status = ("nutrient_level_single_candidate" if len(ids) == 1
              else "nutrient_level_only")
    return {"status": status, "methodId": ",".join(ids),
            "description": "；".join(descriptions[:3]) + ("…" if len(descriptions) > 3 else ""),
            "technique": techniques.pop() if len(techniques) == 1 else None,
            "code": code_list[0] if code_list else None,
            "candidates": len(ids)}


def import_sample(db_path: Path,
                  json_path: Path,
                  csv_dir: Path,
                  size: int = 8,
                  dataset_meta: Optional[Dict] = None,
                  extra_ids: Optional[Iterable[int]] = None) -> Dict:
    """把选中的小样本导入 staging。幂等、原子、不覆盖旧版本。"""
    json_path = Path(json_path)
    csv_dir = Path(csv_dir)
    foods = load_foods(json_path)
    audit = data_type_audit(foods)
    sample = select_sample(foods, size=size, extra_ids=extra_ids)

    json_sha = sha256_file(json_path)
    csv_sub_sha = sha256_file(csv_dir / "sub_sample_result.csv") \
        if (csv_dir / "sub_sample_result.csv").exists() else None
    ids = ",".join(str(x) for x in sample["fdcIds"])
    input_sha = hashlib.sha256(
        f"{json_sha}|{csv_sub_sha}|{ids}|{ADAPTER_VERSION}".encode("utf-8")).hexdigest()
    content_version = f"cv-usda-{input_sha[:12]}"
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
                "contentVersion": content_version, "audit": audit, "sample": {
                    "size": sample["size"], "fdcIds": sample["fdcIds"],
                    "covered": sample["covered"],
                    "uncoveredKinds": sample["uncoveredKinds"]}}

    started = _now()
    conn.execute(
        """INSERT OR REPLACE INTO import_batch
           (batch_id, dataset_id, input_sha256, records_sha256, components_sha256,
            importer_version, schema_version, content_version, status, started_at, note)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (batch_id, DATASET_ID, input_sha, json_sha, csv_sub_sha, ADAPTER_VERSION,
         SCHEMA_VERSION, content_version, "running", started, "USDA Foundation 小样本"))
    conn.commit()

    methods, by_nutrient = load_lab_methods(csv_dir)
    codes = load_lab_method_codes(csv_dir)
    dataset_meta = dataset_meta or {}

    try:
        conn.execute(
            """INSERT INTO source_dataset
               (dataset_id, name, publisher, edition, release, url, licence,
                access_status, independence_status, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(dataset_id) DO UPDATE SET release=excluded.release""",
            (DATASET_ID, "USDA FoodData Central — Foundation Foods",
             "USDA", "Foundation", "2026-10-29",
             "https://fdc.nal.usda.gov/download-datasets/",
             "USDA FoodData Central data（见 API Guide 许可段落）",
             "bulk-download", "unknown", _now()))

        for role, path in (("usda_json", json_path),
                           ("usda_csv_sub_sample", csv_dir / "sub_sample_result.csv")):
            if path.exists():
                sha = sha256_file(path)
                conn.execute(
                    """INSERT INTO source_artifact
                       (artifact_id, dataset_id, role, filename, sha256, byte_size,
                        media_type, is_raw_http, raw_http_sha256, captured_at,
                        source_url, note)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(dataset_id, sha256, role) DO NOTHING""",
                    (sha, DATASET_ID, role, path.name, sha, path.stat().st_size,
                     "application/json" if path.suffix == ".json" else "text/csv",
                     1, sha, dataset_meta.get("retrievedAt"), dataset_meta.get("url"),
                     "官方发布包内文件（ZIP 已固定，hash 见 inventory）"))

        imported_obs = 0
        definitions_seen = set()
        for food in sample["foods"]:
            fdc_id = str(food["fdcId"])
            source_food_id = f"{DATASET_ID}:{fdc_id}:{content_version}"
            conn.execute(
                """INSERT INTO source_food
                   (source_food_id, dataset_id, source_record_id, content_version,
                    batch_id, source_url, food_name_raw, basis_text, basis_mass_g,
                    edible_basis, source_version, cfcd_food_code, local_food_id,
                    binding_status, review_status, activation_allowed, artifact_id,
                    created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(dataset_id, source_record_id, content_version) DO NOTHING""",
                (source_food_id, DATASET_ID, fdc_id, content_version, batch_id,
                 "https://fdc.nal.usda.gov/food-details/" + fdc_id,
                 food.get("description"), "per 100g（foodNutrient.amount）", "100",
                 None,                      # 可食部处理方式未核
                 "2026-10-29",
                 None, None,                # cfcd 编码 / 本地 foodId 都不填
                 "unbound", "pending", 0, None, _now()))

            ndb = food.get("ndbNumber")
            if ndb:
                conn.execute(
                    """INSERT INTO source_food_external_id
                       (source_food_id, scheme, value) VALUES (?,?,?)
                       ON CONFLICT(source_food_id, scheme) DO NOTHING""",
                    (source_food_id, "usda_ndb", str(ndb)))

            for fn in food.get("foodNutrients") or []:
                nutrient = fn.get("nutrient") or {}
                name = nutrient.get("name")
                if not name:
                    continue
                definition_id = f"{DATASET_ID}:{name}"
                if definition_id not in definitions_seen:
                    conn.execute(
                        """INSERT INTO nutrient_definition
                           (definition_id, dataset_id, component_group, label_raw,
                            label_normalized, unit_canonical, is_nutrient_content,
                            non_content_reason, is_group_total, definition_version,
                            note, created_at)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                           ON CONFLICT(dataset_id, label_raw, definition_version)
                           DO NOTHING""",
                        (definition_id, DATASET_ID, "USDA", name, name,
                         nutrient.get("unitName"), 1, None, 0, "v1",
                         f"nutrient_nbr={nutrient.get('number')}; rank={nutrient.get('rank')}",
                         _now()))
                    definitions_seen.add(definition_id)

                amount = fn.get("amount")
                value_text = None if amount is None else str(amount)
                status = "reported" if amount is not None else "blank"
                if amount == 0:
                    status = "zero"

                observation_id = hashlib.sha256(
                    f"{source_food_id}|{definition_id}|{fn.get('id')}|{content_version}"
                    .encode("utf-8")).hexdigest()[:20]
                locator = f"foodNutrient:id={fn.get('id')}"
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
                     content_version, value_text, value_text,
                     nutrient.get("unitName"), status,
                     str(nutrient.get("rank")) if nutrient.get("rank") is not None else None,
                     None, locator, "pending", 0, _now()))

                derivation = fn.get("foodNutrientDerivation") or {}
                method = _method_for(nutrient.get("id"), methods, by_nutrient, codes)
                conn.execute(
                    """INSERT INTO observation_provenance
                       (observation_id, dataset_id, food_nutrient_id, derivation_code,
                        derivation_description, data_points, median, lab_method_id,
                        lab_method_code, lab_method_description, lab_method_technique,
                        method_status, source_locator, note)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(observation_id) DO NOTHING""",
                    (observation_id, DATASET_ID, str(fn.get("id")),
                     derivation.get("code"), derivation.get("description"),
                     fn.get("dataPoints"),
                     str(fn.get("median")) if fn.get("median") is not None else None,
                     method["methodId"], method["code"], method["description"],
                     method["technique"], method["status"], locator,
                     "derivation=AS 表示由分项求和，本身是派生值" if
                     derivation.get("code") == "AS" else None))
                imported_obs += 1

        conn.execute(
            """UPDATE import_batch
               SET status='ok', expected_foods=?, imported_foods=?,
                   expected_observations=?, imported_observations=?, finished_at=?
               WHERE batch_id=?""",
            (len(sample["foods"]), len(sample["foods"]), imported_obs, imported_obs,
             _now(), batch_id))
        conn.commit()
        conn.close()
        return {"status": "ok", "replayed": False, "batchId": batch_id,
                "foods": len(sample["foods"]), "observations": imported_obs,
                "contentVersion": content_version, "audit": audit,
                "sample": {"size": sample["size"], "fdcIds": sample["fdcIds"],
                           "covered": sample["covered"],
                           "uncoveredKinds": sample["uncoveredKinds"]}}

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

def verify_sample(db_path: Path, batch_id: str, json_path: Path) -> Dict:
    """把库里的观察与 JSON 逐条对账：amount、单位、状态、derivation。"""
    conn = connect(db_path)
    conn.row_factory = sqlite3.Row
    batch = conn.execute("SELECT * FROM import_batch WHERE batch_id=?",
                         (batch_id,)).fetchone()
    if not batch:
        conn.close()
        return {"ok": False, "reason": "batch_not_found"}

    cv = batch["content_version"]
    rows = conn.execute(
        """SELECT o.observation_id, o.value_text, o.unit, o.value_status,
                  f.source_record_id, d.label_raw,
                  p.derivation_code, p.food_nutrient_id
           FROM nutrient_observation o
           JOIN source_food f ON f.source_food_id = o.source_food_id
           JOIN nutrient_definition d ON d.definition_id = o.definition_id
           LEFT JOIN observation_provenance p ON p.observation_id = o.observation_id
           WHERE o.content_version=?""", (cv,)).fetchall()
    index = {(r["source_record_id"], r["label_raw"], r["food_nutrient_id"]): r
             for r in rows}

    foods = {str(f["fdcId"]): f for f in load_foods(json_path)}
    expected = 0
    mismatches: List[Dict] = []
    for fdc_id, food in foods.items():
        for fn in food.get("foodNutrients") or []:
            name = (fn.get("nutrient") or {}).get("name")
            key = (fdc_id, name, str(fn.get("id")))
            if key not in index:
                continue          # 未选入本批次
            expected += 1
            row = index[key]
            amount = fn.get("amount")
            want_value = None if amount is None else str(amount)
            want_status = "zero" if amount == 0 else (
                "reported" if amount is not None else "blank")
            want_unit = (fn.get("nutrient") or {}).get("unitName")
            want_code = (fn.get("foodNutrientDerivation") or {}).get("code")
            for field, want in (("value_text", want_value), ("value_status", want_status),
                                ("unit", want_unit), ("derivation_code", want_code)):
                got = row[field]
                if (want or None) != (got or None):
                    mismatches.append({"kind": field,
                                       "detail": f"{key}: JSON={want!r} 库={got!r}"})

    if expected != len(rows):
        mismatches.append({"kind": "count",
                           "detail": f"JSON 选中 {expected} 条，库内 {len(rows)} 条"})

    pending = conn.execute(
        """SELECT COUNT(*) FROM nutrient_observation
           WHERE content_version=? AND (review_status<>'pending' OR activation_allowed<>0)""",
        (cv,)).fetchone()[0]
    if pending:
        mismatches.append({"kind": "not_pending", "detail": f"{pending} 条非 pending"})
    conn.close()

    return {"ok": not mismatches, "batchId": batch_id, "contentVersion": cv,
            "dbRows": len(rows), "expectedRows": expected,
            "mismatchCount": len(mismatches), "mismatches": mismatches[:30]}


# ---------------------------------------------------------------- derivation 分类

def derivation_breakdown(db_path: Path, batch_id: str) -> Dict:
    """按 derivation code 分类计数，并**强制与观察总数对齐**。

    为什么要有这个函数
    ------------------
    分类计数之和必须等于观察总数。少一条就说明有一类没被命名 ——
    上一版把"未标注"混在总数里没单独交代，读的人一加就少一条。
    所以这里：
    1. 显式给 `unlabelled` 桶，列出具体是哪条记录
    2. `balanced` 字段直接给出校验结果
    3. 不平衡就抛错，不返回一个"看起来正常"的统计
    """
    conn = connect(db_path)
    conn.row_factory = sqlite3.Row
    batch = conn.execute("SELECT content_version FROM import_batch WHERE batch_id=?",
                         (batch_id,)).fetchone()
    if not batch:
        conn.close()
        raise ValueError(f"批次不存在: {batch_id}")
    cv = batch["content_version"]

    counts = {r["derivation_code"] or "unlabelled": r["n"] for r in conn.execute(
        """SELECT p.derivation_code, COUNT(*) AS n
           FROM observation_provenance p
           JOIN nutrient_observation o ON o.observation_id = p.observation_id
           WHERE o.content_version=? GROUP BY 1""", (cv,))}

    observations = conn.execute(
        "SELECT COUNT(*) AS n FROM nutrient_observation WHERE content_version=?",
        (cv,)).fetchone()["n"]

    unlabelled = [dict(r) for r in conn.execute(
        """SELECT f.source_record_id AS fdcId, f.food_name_raw AS food,
                  d.label_raw AS nutrient, o.value_text, o.value_status
           FROM observation_provenance p
           JOIN nutrient_observation o ON o.observation_id = p.observation_id
           JOIN source_food f ON f.source_food_id = o.source_food_id
           JOIN nutrient_definition d ON d.definition_id = o.definition_id
           WHERE o.content_version=? AND p.derivation_code IS NULL""", (cv,))]
    conn.close()

    total = sum(counts.values())
    if total != observations:
        raise ValueError(
            f"derivation 分类之和 {total} ≠ 观察总数 {observations}，有类别未命名")

    return {
        "counts": counts,
        "total": total,
        "observations": observations,
        "balanced": total == observations,
        "unlabelled": unlabelled,
        "note": ("分类之和必须等于观察总数；`unlabelled` 是来源未标注 derivation 的记录，"
                 "单独列出而不是并进其他类"),
    }


# ---------------------------------------------------------------- 纤维共存

def fiber_check(db_path: Path, batch_id: str) -> Dict:
    """用真实数据跑纤维守卫：USDA 确实分别提供三项。"""
    conn = connect(db_path)
    conn.row_factory = sqlite3.Row
    batch = conn.execute("SELECT content_version FROM import_batch WHERE batch_id=?",
                         (batch_id,)).fetchone()
    cv = batch["content_version"]
    rows = [dict(r) for r in conn.execute(
        """SELECT o.source_food_id AS sourceFoodId, d.label_raw AS labelRaw,
                  o.value_text AS value, o.value_status
           FROM nutrient_observation o
           JOIN nutrient_definition d ON d.definition_id=o.definition_id
           WHERE o.content_version=? AND d.label_raw LIKE 'Fiber%'""", (cv,))]
    conn.close()

    mappings = [{"labelRaw": k, "canonicalConcept": v} for k, v in FIBER_NAMES.items()]
    result = fiber_guard(rows, mappings)
    return {
        "fiberObservations": len(rows),
        "coexistence": result["coexistence"],
        "pendingDifferences": result["pendingDifferences"],
        "unsourced": result["unsourced"],
        "ok": result["ok"],
    }
