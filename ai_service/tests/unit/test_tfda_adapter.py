# -*- coding: utf-8 -*-
"""S2.2 TFDA 适配的正反例（docs/166）。

五条要点：
1. 两种计量基准不能混成一个值
2. 廢棄率是来源属性，不是食部
3. 比值型条目（P/M/S）保持原文，不解析成数字
4. 重复行全部保留，靠行号定位，不覆盖不取首条
5. 回滚不留孤儿，不影响其他来源
"""

import csv
import os
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services.food_staging import init_schema, orphan_report, rollback_batch  # noqa: E402
from services.tfda_adapter import (  # noqa: E402
    COLUMNS,
    basis_report,
    batch_profile,
    identity_check,
    import_sample,
    parse_value,
    profile,
    select_sample,
)

REPO = Path(__file__).resolve().parents[3]
REAL_CSV = REPO / "test_results" / "s2-tfda-20261102" / "20_2.csv"
HAS_REAL = REAL_CSV.exists()


def row(food_id="A0100101", name="白米", category="穀物類", data_cat="樣品基本資料",
        item="熱量", item_group="一般成分", unit="kcal",
        per_100g="117", samples="1", sd="", per_unit="117",
        per_unit_weight="0.0克", per_unit_weight_value="0", waste="0.0"):
    return {
        "食品分類": category, "資料類別": data_cat, "整合編號": food_id,
        "樣品名稱": name, "俗名": "", "樣品英文名稱": "", "內容物描述": "",
        "廢棄率": waste, "分析項分類": item_group, "分析項": item,
        "含量單位": unit, "每100克含量": per_100g, "樣本數": samples,
        "標準差": sd, "每單位含量": per_unit, "每單位重": per_unit_weight,
        "每單位重含量": per_unit_weight_value,
    }


def write_csv(tmp_path, rows, name="tfda.csv"):
    path = tmp_path / name
    with open(path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(COLUMNS))
        writer.writeheader()
        for item in rows:
            writer.writerow(item)
    return path


def make_db(tmp_path):
    db = tmp_path / "staging.db"
    conn = sqlite3.connect(str(db))
    init_schema(conn)
    conn.close()
    return db


# ---------------------------------------------------------------- 1. 取值解析

def test_blank_is_not_zero():
    assert parse_value("") == (None, "blank", None)
    assert parse_value("   ") == (None, "blank", None)


def test_zero_is_its_own_status():
    assert parse_value("0") == ("0", "zero", 0.0)
    assert parse_value("0.0") == ("0.0", "zero", 0.0)


def test_reported_keeps_original_text():
    """数值保留原文，不把 1.80 变成 1.8。"""
    text, status, numeric = parse_value("  1.80 ")
    assert text == "1.80" and status == "reported" and numeric == 1.8


def test_ratio_text_is_non_numeric_not_parsed():
    """P/M/S 的 `1.00/1.69/3.20` 是比值三元组，不能当单一含量解析。"""
    text, status, numeric = parse_value("1.00/1.69/3.20")
    assert status == "non_numeric"
    assert text == "1.00/1.69/3.20"
    assert numeric is None


def test_non_numeric_never_becomes_reported():
    for raw in ("1.00/1.69/3.20", "3.02/1.00/2.37", "1.0/2"):
        assert parse_value(raw)[1] == "non_numeric"


# ---------------------------------------------------------------- 2. 结构盘点

def test_profile_counts_duplicates(tmp_path):
    rows = [row(item="熱量", per_100g="117"), row(item="熱量", per_100g="120")]
    path = write_csv(tmp_path, rows)
    p = profile(path)
    assert p["rows"] == 2
    assert p["duplicateCombos"] == 1
    assert p["duplicateRows"] == 2


def test_profile_flags_unknown_units(tmp_path):
    path = write_csv(tmp_path, [row(unit="ppm")])
    p = profile(path)
    assert "ppm" in p["unknownUnits"]


def test_profile_separates_value_states(tmp_path):
    rows = [
        row(item="A", per_100g="117"),
        row(item="B", per_100g="0"),
        row(item="C", per_100g=""),
        row(item="D", per_100g="1.00/2.00/3.00", unit=""),
    ]
    p = profile(write_csv(tmp_path, rows))
    assert p["valueStatus"] == {"reported": 1, "zero": 1,
                               "blank": 1, "non_numeric": 1}


# ---------------------------------------------------------------- 3. 身份

def test_identity_conflict_detected(tmp_path):
    rows = [row(name="白米"), row(name="糙米", item="蛋白質")]
    ident = identity_check(write_csv(tmp_path, rows))
    assert ident["usableAsKey"] is False
    assert ident["nameConflicts"]


def test_identity_clean_is_usable(tmp_path):
    rows = [row(item="熱量"), row(item="蛋白質", unit="g", per_100g="2.6")]
    ident = identity_check(write_csv(tmp_path, rows))
    assert ident["usableAsKey"] is True
    assert ident["nameConflicts"] == {}


# ---------------------------------------------------------------- 4. 两种基准

def test_basis_report_does_not_merge(tmp_path):
    rows = [
        row(item="A", per_100g="117", per_unit="117"),
        row(item="B", per_100g="2.6", per_unit=""),
    ]
    report = basis_report(write_csv(tmp_path, rows))
    assert report["bothPresentEqual"] == 1
    assert report["onlyPer100g"] == 1
    assert report["bothPresentDiffer"] == 0


def test_two_bases_stored_separately(tmp_path):
    """每100克 与 每單位 都保留原文，不合并成一个值。"""
    db = make_db(tmp_path)
    path = write_csv(tmp_path, [row(per_100g="117", per_unit="117")])
    result = import_sample(db, path, size=1)

    conn = sqlite3.connect(str(db))
    alt = conn.execute(
        "SELECT alternate_bases, basis_kind FROM observation_provenance").fetchone()
    conn.close()
    assert alt[1] == "per_100g"
    import json
    payload = json.loads(alt[0])
    assert payload["per100g"] == "117"
    assert payload["perUnit"] == "117"
    assert "perUnitWeight" in payload


# ---------------------------------------------------------------- 5. 廢棄率

def test_waste_saved_as_attribute_not_edible_basis(tmp_path):
    """廢棄率存成来源属性；edible_basis 保持 NULL，不换算食部。"""
    db = make_db(tmp_path)
    path = write_csv(tmp_path, [row(waste="62.2")])
    result = import_sample(db, path, size=1)

    conn = sqlite3.connect(str(db))
    attr = conn.execute(
        "SELECT name, value_raw, value_num, unit FROM source_food_attribute").fetchone()
    edible = conn.execute("SELECT edible_basis FROM source_food").fetchone()[0]
    conn.close()

    assert attr == ("廢棄率", "62.2", 62.2, "%")
    assert edible is None, "不能把废弃率换算成食部"


def test_waste_does_not_change_nutrient_basis(tmp_path):
    db = make_db(tmp_path)
    path = write_csv(tmp_path, [row(waste="50.0", per_100g="117")])
    import_sample(db, path, size=1)
    conn = sqlite3.connect(str(db))
    basis = conn.execute("SELECT basis_text, basis_mass_g FROM source_food").fetchone()
    conn.close()
    assert basis == ("每100克含量", "100")


# ---------------------------------------------------------------- 6. 重复行保留

def test_duplicate_rows_are_both_kept(tmp_path):
    """同食物同分析项出现两行 → 两行都保留，靠行号区分，不覆盖。"""
    db = make_db(tmp_path)
    rows = [row(item="熱量", per_100g="117"), row(item="熱量", per_100g="120")]
    path = write_csv(tmp_path, rows)
    result = import_sample(db, path, size=1)
    assert result["observations"] == 2

    conn = sqlite3.connect(str(db))
    got = [r[0] for r in conn.execute(
        "SELECT value_text FROM nutrient_observation ORDER BY source_locator")]
    locators = [r[0] for r in conn.execute(
        "SELECT source_locator FROM nutrient_observation ORDER BY source_locator")]
    conn.close()
    assert got == ["117", "120"], "不能取第一条，也不能取平均"
    assert len(set(locators)) == 2


# ---------------------------------------------------------------- 7. 导入与隔离

@pytest.mark.skipif(not HAS_REAL, reason="缺少 TFDA 采集产物（test_results 不入库）")
def test_real_import_and_verify(tmp_path):
    from services.tfda_adapter import verify_sample
    db = make_db(tmp_path)
    result = import_sample(db, REAL_CSV, size=6,
                           dataset_meta={"retrievedAt": "2026-11-02T20:05:00+08:00",
                                         "fileDatedAt": "2026-10-05"})
    assert result["status"] == "ok"
    assert result["foods"] == 6
    assert result["observations"] == 6 * 104

    verify = verify_sample(db, result["batchId"], REAL_CSV)
    assert verify["ok"], verify["mismatches"][:3]
    assert verify["dbRows"] == verify["expectedRows"]


@pytest.mark.skipif(not HAS_REAL, reason="缺少 TFDA 采集产物")
def test_real_reimport_is_idempotent(tmp_path):
    db = make_db(tmp_path)
    meta = {"retrievedAt": "2026-11-02T20:05:00+08:00", "fileDatedAt": "2026-10-05"}
    first = import_sample(db, REAL_CSV, size=6, dataset_meta=meta)
    second = import_sample(db, REAL_CSV, size=6, dataset_meta=meta)
    assert second["replayed"] is True
    assert second["batchId"] == first["batchId"]

    conn = sqlite3.connect(str(db))
    assert conn.execute("SELECT COUNT(*) FROM nutrient_observation").fetchone()[0] \
        == first["observations"]
    conn.close()


@pytest.mark.skipif(not HAS_REAL, reason="缺少 TFDA 采集产物")
def test_real_rollback_leaves_no_orphans(tmp_path):
    """回滚必须把 provenance / 属性一起清掉，不能留孤儿。"""
    db = make_db(tmp_path)
    result = import_sample(db, REAL_CSV, size=6,
                           dataset_meta={"retrievedAt": "2026-11-02T20:05:00+08:00",
                                         "fileDatedAt": "2026-10-05"})
    assert orphan_report(db)["total"] == 0
    rollback_batch(db, result["batchId"])
    report = orphan_report(db)
    assert report["total"] == 0, report


@pytest.mark.skipif(not HAS_REAL, reason="缺少 TFDA 采集产物")
def test_real_import_does_not_touch_other_sources(tmp_path):
    db = make_db(tmp_path)
    conn = sqlite3.connect(str(db))
    conn.execute("""INSERT INTO source_dataset (dataset_id,name,independence_status,created_at)
                    VALUES ('cn-cfcd-nlc','国内','unknown','2026-11-02T00:00:00+00:00')""")
    conn.execute("""INSERT INTO source_food (source_food_id,dataset_id,source_record_id,
                      content_version,batch_id,source_url,food_name_raw,review_status,
                      activation_allowed,created_at)
                    VALUES ('cn1','cn-cfcd-nlc','473','cv-021fd7293908','b-cn','u','菠菜',
                            'pending',0,'2026-11-02T00:00:00+00:00')""")
    conn.execute("""INSERT INTO nutrient_definition (definition_id,dataset_id,label_raw,
                      is_nutrient_content,definition_version,created_at)
                    VALUES ('cn:钙','cn-cfcd-nlc','钙(Ca)',1,'v1','2026-11-02T00:00:00+00:00')""")
    conn.execute("""INSERT INTO nutrient_observation (observation_id,batch_id,source_food_id,
                      definition_id,content_version,amount_raw,value_text,unit,value_status,
                      source_locator,review_status,activation_allowed,created_at)
                    VALUES ('cnobs','b-cn','cn1','cn:钙','cv-021fd7293908','66mg','66','mg',
                            'reported','L43','pending',0,'2026-11-02T00:00:00+00:00')""")
    conn.commit()
    conn.close()

    result = import_sample(db, REAL_CSV, size=6,
                           dataset_meta={"retrievedAt": "2026-11-02T20:05:00+08:00",
                                         "fileDatedAt": "2026-10-05"})
    rollback_batch(db, result["batchId"])

    conn = sqlite3.connect(str(db))
    cn = conn.execute(
        "SELECT COUNT(*) FROM nutrient_observation WHERE content_version='cv-021fd7293908'"
    ).fetchone()[0]
    tfda = conn.execute(
        "SELECT COUNT(*) FROM nutrient_observation WHERE content_version LIKE 'cv-tfda-%'"
    ).fetchone()[0]
    conn.close()
    assert cn == 1, "国内批次必须不受影响"
    assert tfda == 0


@pytest.mark.skipif(not HAS_REAL, reason="缺少 TFDA 采集产物")
def test_real_batch_keeps_all_states_and_units(tmp_path):
    db = make_db(tmp_path)
    result = import_sample(db, REAL_CSV, size=6,
                           dataset_meta={"retrievedAt": "2026-11-02T20:05:00+08:00",
                                         "fileDatedAt": "2026-10-05"})
    bp = batch_profile(db, result["batchId"])
    # 四类状态都出现，且比值单列一档
    assert set(bp["valueStatus"]) == {"reported", "zero", "blank", "non_numeric"}
    # 单位保持原样：ug 不改写为 μg，I.U. 不当成质量
    assert "ug" in bp["unit"]
    assert "I.U." in bp["unit"]
    # 两种資料類別都进来了
    assert set(bp["dataCategory"]) == {"樣品基本資料", "樣品平均值"}
    # 廢棄率只作属性，没有改 edible_basis
    assert bp["edibleBasisSet"] == 0


@pytest.mark.skipif(not HAS_REAL, reason="缺少 TFDA 采集产物")
def test_sample_covers_all_kinds(tmp_path):
    sample = select_sample(REAL_CSV, size=6)
    assert sample["uncoveredKinds"] == [], sample["uncoveredKinds"]
    assert sample["size"] == 6
