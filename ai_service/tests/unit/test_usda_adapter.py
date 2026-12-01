# -*- coding: utf-8 -*-
"""S2.1 USDA Foundation 适配的正反例（docs/165）。

要点：
1. 不预设包内全是 Foundation —— 先统计 data_type
2. 不预设能找到纤维三项共存 —— 找不到就报"未覆盖"，不合成
3. `derivation code` 不是方法；成分级方法记录也不能绑到具体数值
4. 缺失是不出现，不是 0
5. 重复导入不重复、回滚不影响其他批次、不影响国内批次
"""

import json
import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services.usda_adapter import (  # noqa: E402
    FIBER_NAMES,
    TARGET_NUTRIENTS,
    _method_for,
    data_type_audit,
    import_sample,
    load_foods,
    select_sample,
    verify_sample,
)
from services.food_staging import init_schema, rollback_batch  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
REAL = REPO / "test_results" / "s2-usda-foundation-20261029"
REAL_JSON = REAL / "FoodData_Central_foundation_food_json_2026-10-29.json"
REAL_CSV = REAL / "FoodData_Central_foundation_food_csv_2026-10-29"
HAS_REAL = REAL_JSON.exists()


def nutrient(nid, name, unit="g", number="1", rank=100):
    return {"id": nid, "number": number, "name": name, "rank": rank, "unitName": unit}


def food(fdc_id, description, nutrients, data_type="Foundation"):
    return {
        "fdcId": fdc_id,
        "description": description,
        "dataType": data_type,
        "foodClass": "FinalFood",
        "ndbNumber": str(fdc_id),
        "foodNutrients": nutrients,
    }


def fn(nid, name, amount, code="A", unit="g", fn_id=None):
    return {
        "type": "FoodNutrient",
        "id": fn_id or nid * 10,
        "nutrient": nutrient(nid, name, unit),
        "amount": amount,
        "dataPoints": 3,
        "median": amount,
        "foodNutrientDerivation": {"code": code, "description": code},
    }


def write_json(tmp_path, foods, name="foundation.json"):
    path = tmp_path / name
    path.write_text(json.dumps({"FoundationFoods": foods}, ensure_ascii=False),
                    encoding="utf-8")
    return path


def make_db(tmp_path):
    db = tmp_path / "staging.db"
    conn = sqlite3.connect(str(db))
    init_schema(conn)
    conn.close()
    return db


# ---------------------------------------------------------------- 1. data_type 不预设

def test_data_type_audit_counts_before_filtering():
    """不预设全部是 Foundation —— 先统计再筛。"""
    foods = [
        food(1, "A", [], "Foundation"),
        food(2, "B", [], "Foundation"),
        food(3, "C", [], "SR Legacy"),
        food(4, "D", [], "Branded"),
    ]
    audit = data_type_audit(foods)
    assert audit["counts"] == {"Foundation": 2, "SR Legacy": 1, "Branded": 1}
    assert audit["kept"] == 2 and audit["rejected"] == 2
    assert audit["allMatch"] is False
    assert set(audit["rejectedIds"]) == {3, 4}


def test_data_type_all_match_when_pure():
    audit = data_type_audit([food(1, "A", []), food(2, "B", [])])
    assert audit["allMatch"] is True and audit["rejected"] == 0


# ---------------------------------------------------------------- 2. 选样与覆盖

def test_sample_reports_uncovered_kinds_instead_of_faking():
    """没有纤维共存样本时，如实报告未覆盖，不合成。"""
    foods = [
        food(10, "Only A", [fn(1003, "Protein", 5.0, "A")]),
        food(11, "Only AS", [fn(1079, "Fiber, total dietary", 2.0, "AS")]),
    ]
    sample = select_sample(foods, size=5)
    assert "fiber_coexistence" in sample["uncoveredKinds"]
    assert "有形态未覆盖" in sample["note"]
    # 不因为缺样本就造数据
    assert sample["size"] == 2


def test_sample_is_deterministic():
    foods = [food(i, f"F{i}", [fn(1003, "Protein", 1.0, "A")]) for i in (5, 3, 9, 1)]
    a = select_sample(foods, size=3)["fdcIds"]
    b = select_sample(foods, size=3)["fdcIds"]
    assert a == b == sorted(a)


def test_sample_covers_fiber_coexistence_when_present():
    foods = [food(20, "Three fibers", [
        fn(1079, "Fiber, total dietary", 3.0, "AS"),
        fn(1082, "Fiber, soluble", 1.0, "A"),
        fn(1084, "Fiber, insoluble", 2.0, "A"),
    ])]
    sample = select_sample(foods, size=3)
    assert sample["covered"]["fiber_coexistence"] == [20]
    assert "fiber_coexistence" not in sample["uncoveredKinds"]


def test_extra_ids_are_honored():
    foods = [food(i, f"F{i}", [fn(1003, "Protein", 1.0, "A")]) for i in (1, 2, 3, 4)]
    sample = select_sample(foods, size=2, extra_ids=[4])
    assert 4 in sample["fdcIds"]


# ---------------------------------------------------------------- 3. 方法语义

def test_method_none_when_nutrient_has_no_record():
    result = _method_for(9999, {}, {}, {})
    assert result["status"] == "none" and result["methodId"] is None


def test_method_is_nutrient_level_only_not_value_level():
    """成分有多个方法记录 → nutrient_level_only，不能说这条值用了某个方法。"""
    methods = {"1008": {"description": "AOAC 991.43", "technique": "Enzymatic-gravimetric"},
               "1094": {"description": "AOAC 985.29", "technique": "Enzymatic/gravimetric"}}
    result = _method_for(1079, methods, {"1079": ["1008", "1094"]}, {})
    assert result["status"] == "nutrient_level_only"
    assert result["candidates"] == 2
    assert "AOAC 991.43" in result["description"]


def test_single_candidate_is_still_not_proof_of_use():
    """唯一候选也不等于这条值用了它 —— 状态名里必须带 candidate。"""
    methods = {"1008": {"description": "AOAC 991.43", "technique": "Enzymatic-gravimetric"}}
    result = _method_for(1079, methods, {"1079": ["1008"]}, {})
    assert result["status"] == "nutrient_level_single_candidate"
    assert result["candidates"] == 1
    # 不允许出现"已确定"式的状态名
    assert result["status"] not in ("single", "confirmed", "determined")


def test_derivation_codes_are_not_methods():
    """AS/NC 是推导方式，不是实验方法。"""
    from services.food_source_dictionary import DERIVATION_CODES
    for code in ("A", "AS", "NC"):
        assert DERIVATION_CODES[code]["impliesMethod"] is False
    assert "派生值" in DERIVATION_CODES["AS"]["note"]


# ---------------------------------------------------------------- 4. 导入（真实夹具）

@pytest.mark.skipif(not HAS_REAL, reason="缺少 USDA 采集产物（test_results 不入库）")
def test_real_import_and_verify(tmp_path):
    db = make_db(tmp_path)
    result = import_sample(db, REAL_JSON, REAL_CSV, size=9, extra_ids=[746764])
    assert result["status"] == "ok"
    assert result["foods"] == 9
    assert result["audit"]["allMatch"] is True

    verify = verify_sample(db, result["batchId"], REAL_JSON)
    assert verify["ok"], verify["mismatches"][:3]
    assert verify["dbRows"] == verify["expectedRows"]


@pytest.mark.skipif(not HAS_REAL, reason="缺少 USDA 采集产物")
def test_real_reimport_is_idempotent(tmp_path):
    db = make_db(tmp_path)
    first = import_sample(db, REAL_JSON, REAL_CSV, size=9, extra_ids=[746764])
    second = import_sample(db, REAL_JSON, REAL_CSV, size=9, extra_ids=[746764])
    assert second["replayed"] is True
    assert second["batchId"] == first["batchId"]

    conn = sqlite3.connect(str(db))
    obs = conn.execute("SELECT COUNT(*) FROM nutrient_observation").fetchone()[0]
    batches = conn.execute("SELECT COUNT(*) FROM import_batch").fetchone()[0]
    conn.close()
    assert obs == first["observations"]
    assert batches == 1


@pytest.mark.skipif(not HAS_REAL, reason="缺少 USDA 采集产物")
def test_all_imported_observations_stay_pending(tmp_path):
    db = make_db(tmp_path)
    import_sample(db, REAL_JSON, REAL_CSV, size=9, extra_ids=[746764])
    conn = sqlite3.connect(str(db))
    bad = conn.execute(
        """SELECT COUNT(*) FROM nutrient_observation
           WHERE review_status<>'pending' OR activation_allowed<>0""").fetchone()[0]
    conn.close()
    assert bad == 0


@pytest.mark.skipif(not HAS_REAL, reason="缺少 USDA 采集产物")
def test_rollback_does_not_touch_other_batches(tmp_path):
    """回滚只删本批次内容版本，其他批次与国内批次不受影响。"""
    db = make_db(tmp_path)
    # 先造一条"国内"观察作为隔离参照
    conn = sqlite3.connect(str(db))
    conn.execute(
        """INSERT INTO source_dataset (dataset_id,name,independence_status,created_at)
           VALUES ('cn-cfcd-nlc','国内','unknown','2026-11-02T00:00:00+00:00')""")
    conn.execute(
        """INSERT INTO source_food (source_food_id,dataset_id,source_record_id,
             content_version,batch_id,source_url,food_name_raw,review_status,
             activation_allowed,created_at)
           VALUES ('cn1','cn-cfcd-nlc','473','cv-021fd7293908','b-cn','u','菠菜',
                   'pending',0,'2026-11-02T00:00:00+00:00')""")
    conn.execute(
        """INSERT INTO nutrient_definition (definition_id,dataset_id,label_raw,
             is_nutrient_content,definition_version,created_at)
           VALUES ('cn:钙','cn-cfcd-nlc','钙(Ca)',1,'v1','2026-11-02T00:00:00+00:00')""")
    conn.execute(
        """INSERT INTO nutrient_observation (observation_id,batch_id,source_food_id,
             definition_id,content_version,amount_raw,value_text,unit,value_status,
             source_locator,review_status,activation_allowed,created_at)
           VALUES ('cnobs','b-cn','cn1','cn:钙','cv-021fd7293908','66mg','66','mg',
                   'reported','L43','pending',0,'2026-11-02T00:00:00+00:00')""")
    conn.commit()
    conn.close()

    result = import_sample(db, REAL_JSON, REAL_CSV, size=9, extra_ids=[746764])
    rollback = rollback_batch(db, result["batchId"])
    assert rollback["status"] == "rolled_back"

    conn = sqlite3.connect(str(db))
    usda = conn.execute(
        "SELECT COUNT(*) FROM nutrient_observation WHERE content_version LIKE 'cv-usda-%'"
    ).fetchone()[0]
    cn = conn.execute(
        "SELECT COUNT(*) FROM nutrient_observation WHERE content_version='cv-021fd7293908'"
    ).fetchone()[0]
    status = conn.execute("SELECT status FROM import_batch WHERE batch_id=?",
                          (result["batchId"],)).fetchone()[0]
    conn.close()
    assert usda == 0
    assert cn == 1
    assert status == "rolled_back"


# ---------------------------------------------------------------- 5. 缺失与零值

@pytest.mark.skipif(not HAS_REAL, reason="缺少 USDA 采集产物")
def test_missing_nutrient_is_absent_not_zero(tmp_path):
    """缺失用"不出现"表达；出现且为 0 才是 zero；出现但无值才是 blank。"""
    db = make_db(tmp_path)
    result = import_sample(db, REAL_JSON, REAL_CSV, size=9, extra_ids=[746764])
    conn = sqlite3.connect(str(db))

    zeros = conn.execute(
        "SELECT COUNT(*) FROM nutrient_observation WHERE value_status='zero'"
    ).fetchone()[0]
    # blank 行不允许带数值 —— 空白不能被当成 0
    leaked = conn.execute(
        """SELECT COUNT(*) FROM nutrient_observation
           WHERE value_status IN ('blank','not_measured') AND value_text IS NOT NULL"""
    ).fetchone()[0]

    # 逐条食物找"缺目标成分"的那一条，确认该成分**根本没有观察行**
    foods = [r[0] for r in conn.execute(
        """SELECT source_record_id FROM source_food
           WHERE dataset_id='us-usda-fdc' ORDER BY source_record_id""")]
    found = None
    for fdc in foods:
        present = {r[0] for r in conn.execute(
            """SELECT d.label_raw FROM nutrient_observation o
               JOIN nutrient_definition d ON d.definition_id=o.definition_id
               JOIN source_food f ON f.source_food_id=o.source_food_id
               WHERE f.source_record_id=?""", (fdc,))}
        missing = [t for t in TARGET_NUTRIENTS if t not in present]
        if missing:
            found = (fdc, missing)
            break
    conn.close()

    assert zeros > 0, "样本里应含零值记录"
    assert leaked == 0, "缺失行不能携带数值"
    assert found, "样本里应有缺失的目标成分（否则这条规则没被检验）"
    # 缺失的成分在库里没有行 —— 不是 0 行
    assert all(t not in present for t in found[1])


@pytest.mark.skipif(not HAS_REAL, reason="缺少 USDA 采集产物")
def test_verify_detects_tampered_value(tmp_path):
    db = make_db(tmp_path)
    result = import_sample(db, REAL_JSON, REAL_CSV, size=9, extra_ids=[746764])
    conn = sqlite3.connect(str(db))
    conn.execute("""UPDATE nutrient_observation SET value_text='999'
                    WHERE observation_id=(
                      SELECT observation_id FROM nutrient_observation LIMIT 1)""")
    conn.commit()
    conn.close()
    verify = verify_sample(db, result["batchId"], REAL_JSON)
    assert verify["ok"] is False
    assert any(m["kind"] == "value_text" for m in verify["mismatches"])


# ---------------------------------------------------------------- 5b. derivation 分类必须对齐

@pytest.mark.skipif(not HAS_REAL, reason="缺少 USDA 采集产物")
def test_derivation_breakdown_sums_to_observation_total(tmp_path):
    """分类计数之和必须等于观察总数，缺一类就报错。"""
    from services.usda_adapter import derivation_breakdown
    db = make_db(tmp_path)
    result = import_sample(db, REAL_JSON, REAL_CSV, size=9, extra_ids=[746764])
    breakdown = derivation_breakdown(db, result["batchId"])

    assert breakdown["balanced"] is True
    assert breakdown["total"] == breakdown["observations"] == result["observations"]
    assert sum(breakdown["counts"].values()) == result["observations"]
    # 未标注 derivation 的记录单独成桶，不并进其他类
    assert "unlabelled" in breakdown["counts"]
    assert len(breakdown["unlabelled"]) == breakdown["counts"]["unlabelled"]


@pytest.mark.skipif(not HAS_REAL, reason="缺少 USDA 采集产物")
def test_unlabelled_derivation_row_is_named_not_inferred(tmp_path):
    """那条未标注的记录要能指名道姓，而不是靠推断。"""
    from services.usda_adapter import derivation_breakdown
    db = make_db(tmp_path)
    result = import_sample(db, REAL_JSON, REAL_CSV, size=9, extra_ids=[746764])
    rows = derivation_breakdown(db, result["batchId"])["unlabelled"]
    assert len(rows) == 1
    row = rows[0]
    assert row["fdcId"] == "321360"
    assert row["nutrient"] == "Vitamin A"
    assert row["value_status"] == "blank"


# ---------------------------------------------------------------- 6. 纤维共存（真实）

@pytest.mark.skipif(not HAS_REAL, reason="缺少 USDA 采集产物")
def test_real_fiber_coexistence_is_allowed(tmp_path):
    """USDA 确实分别提供总量与分项 —— 共存合法，不误拒。"""
    from services.food_mapping import fiber_guard
    db = make_db(tmp_path)
    result = import_sample(db, REAL_JSON, REAL_CSV, size=9, extra_ids=[746764])
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute(
        """SELECT o.source_food_id AS sourceFoodId, d.label_raw AS labelRaw,
                  o.value_text AS value
           FROM nutrient_observation o
           JOIN nutrient_definition d ON d.definition_id=o.definition_id
           WHERE o.content_version=? AND d.label_raw LIKE 'Fiber%'""",
        (result["contentVersion"],))]
    conn.close()

    mappings = [{"labelRaw": k, "canonicalConcept": v} for k, v in FIBER_NAMES.items()]
    guard = fiber_guard(rows, mappings)
    assert guard["ok"] is True
    assert len(guard["coexistence"]) >= 1
    assert guard["unsourced"] == []
