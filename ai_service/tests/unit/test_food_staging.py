# -*- coding: utf-8 -*-
"""S1 独立待审层的正反例（docs/162）。

七条验收，一条一个测试组：
1. 六条 / 186 条逐项对账，无静默丢行
2. 同文件重复导入不重复造记录
3. 空白、`—`、零值保持区别
4. 含量不误取排名或同类均值
5. 损坏或截断文件明确失败，不留半批
6. 原文件内容变化生成新版本，不覆盖旧观察
7. 全部保持待审，不能进入正式图表
"""

import csv
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from services.food_staging import (  # noqa: E402
    REQUIRED_COMPONENT_COLUMNS,
    StagingError,
    activation_allowed,
    batch_report,
    connect,
    import_extract,
    init_schema,
    load_components,
    rollback_batch,
    sha256_file,
    verify_batch,
)

REPO = Path(__file__).resolve().parents[3]
REAL = REPO / "test_results" / "official-food-crawl-20261102"

DATASET = {
    "dataset_id": "cn-cfcd-nlc",
    "name": "中国疾控营养与健康所 食物营养成分查询平台",
    "publisher": "中国疾控中心营养与健康所",
    "edition": None,
    "release": None,
    "url": "https://nlc.chinanutri.cn/fq/",
    "licence": "页面声明未经允许不得用于商业目的",
    "access_status": "online-query-only",
    "independence_status": "unknown",
}


# ---------------------------------------------------------------- 夹具构造

def component(group, label, amount, value, unit, status,
              rank="", mean="", locator="L26"):
    return {
        "component_group": group,
        "component_label_raw": label,
        "amount_raw": amount,
        "value": value,
        "unit": unit,
        "value_status": status,
        "rank_raw": rank,
        "peer_mean_raw": mean,
        "source_locator": locator,
    }


def write_fixture(tmp_path, foods, name="a"):
    """按给定食物与成分，同时写出 records.json 与 components.csv（保证两者自洽）。"""
    records = []
    rows = []
    for food in foods:
        records.append({
            "source_record_id": food["id"],
            "source_url": f"https://example.test/foodinfo/{food['id']}.html",
            "food_name_raw": food["name"],
            "capture_file": "tool-batch-1.txt",
            "capture_sha256": "0" * 64,
            "evidence_kind": "web_tool_structured_extract",
            "raw_http_sha256": None,
            "source_version": None,
            "basis_text": "营养成分（每100克）",
            "basis_mass_g": "100",
            "edible_basis": None,
            "review_status": "pending",
            "activation_allowed": False,
            "components": food["components"],
        })
        for comp in food["components"]:
            rows.append({
                "source_record_id": food["id"],
                "food_name_raw": food["name"],
                "source_url": f"https://example.test/foodinfo/{food['id']}.html",
                "basis_text": "营养成分（每100克）",
                "edible_basis": "",
                "source_version": "",
                **comp,
                "review_status": "pending",
                "evidence_kind": "web_tool_structured_extract",
                "capture_sha256": "0" * 64,
            })

    records_path = tmp_path / f"records-{name}.json"
    components_path = tmp_path / f"components-{name}.csv"
    records_path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    with open(components_path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(REQUIRED_COMPONENT_COLUMNS))
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in REQUIRED_COMPONENT_COLUMNS})
    return records_path, components_path


def two_foods():
    """两条食物、各 4 个成分，覆盖 reported / blank / not_measured / zero。"""
    return [
        {"id": "473", "name": "菠菜[赤根菜](鲜)", "components": [
            component("能量与相关成分", "蛋白质(Protein)", "2.6g", "2.6", "g", "reported", "5", "6.7g", "L29"),
            component("能量与相关成分", "总膳食纤维(Dietary fiber)", "", "", "g", "blank", "", "", "L33"),
            component("矿物质", "钙(Ca)", "66mg", "66", "mg", "reported", "31", "84mg", "L43"),
            component("维生素", "α-TE", "—", "", "mg", "not_measured", "", "", "L31"),
        ]},
        {"id": "435", "name": "南瓜(栗面)", "components": [
            component("能量与相关成分", "蛋白质(Protein)", "1.8g", "1.8", "g", "reported", "3", "6.7g", "L29"),
            component("能量与相关成分", "总膳食纤维(Dietary fiber)", "2.70g", "2.70", "g", "reported", "2", "1.3g", "L33"),
            component("维生素", "维生素A(Vitamin)", "0.0μg", "0.0", "μg", "zero", "", "", "L30"),
            component("矿物质", "钙(Ca)", "", "", "mg", "blank", "", "", "L43"),
        ]},
    ]


# ---------------------------------------------------------------- 1. 全量对账

@pytest.mark.skipif(not (REAL / "export" / "records.json").exists(),
                    reason="缺少 158 的采集产物（test_results 不入库）")
def test_real_six_foods_and_186_observations(tmp_path):
    """真实夹具：6 条食物、186 条观察，逐项对账无差异。"""
    records = REAL / "export" / "records.json"
    components = REAL / "export" / "components.csv"
    db = tmp_path / "staging.db"

    result = import_extract(db, records, components, DATASET, [])
    assert result.status == "ok", result.errors
    assert result.foods == 6
    assert result.observations == 186

    verify = verify_batch(db, result.batch_id, records, components)
    assert verify["ok"], verify["mismatches"][:5]
    assert verify["fileRows"] == 186 and verify["dbRows"] == 186
    assert verify["mismatchCount"] == 0


@pytest.mark.skipif(not (REAL / "export" / "records.json").exists(),
                    reason="缺少 158 的采集产物")
def test_real_value_status_breakdown(tmp_path):
    """空白 22 / 未检测 31 / 有值 132 / 零 1 —— 三类缺失不合并。"""
    db = tmp_path / "staging.db"
    result = import_extract(db, REAL / "export" / "records.json",
                            REAL / "export" / "components.csv", DATASET, [])
    report = batch_report(db, result.batch_id)
    assert report["valueStatusBreakdown"] == {
        "reported": 132, "not_measured": 31, "blank": 22, "zero": 1}


# ---------------------------------------------------------------- 2. 幂等

def test_reimport_same_file_does_not_duplicate(tmp_path):
    records, components = write_fixture(tmp_path, two_foods())
    db = tmp_path / "staging.db"

    first = import_extract(db, records, components, DATASET, [])
    second = import_extract(db, records, components, DATASET, [])

    assert first.batch_id == second.batch_id
    assert second.replayed is True

    conn = connect(db)
    assert conn.execute("SELECT COUNT(*) FROM source_food").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM nutrient_observation").fetchone()[0] == 8
    assert conn.execute("SELECT COUNT(*) FROM import_batch").fetchone()[0] == 1
    conn.close()


# ---------------------------------------------------------------- 3. 缺失三态

def test_blank_not_measured_and_zero_stay_distinct(tmp_path):
    records, components = write_fixture(tmp_path, two_foods())
    db = tmp_path / "staging.db"
    result = import_extract(db, records, components, DATASET, [])

    conn = connect(db)
    rows = {r["value_status"]: dict(r) for r in conn.execute(
        """SELECT value_status, amount_raw, value_text FROM nutrient_observation
           WHERE batch_id=?""", (result.batch_id,))}
    conn.close()

    assert rows["blank"]["amount_raw"] == "" and rows["blank"]["value_text"] is None
    assert rows["not_measured"]["amount_raw"] == "—" and rows["not_measured"]["value_text"] is None
    assert rows["zero"]["value_text"] == "0.0"
    assert rows["reported"]["value_text"] is not None


def test_blank_with_a_number_is_rejected(tmp_path):
    """声明空白却带数值 → 明确失败，不静默接受。"""
    foods = two_foods()
    foods[0]["components"][1] = component(
        "能量与相关成分", "总膳食纤维(Dietary fiber)", "", "7.2", "g", "blank", "", "", "L33")
    records, components = write_fixture(tmp_path, foods)
    result = import_extract(tmp_path / "staging.db", records, components, DATASET, [])
    assert result.status == "failed"
    assert result.errors[0]["code"] == "E_STATUS_CONFLICT"


def test_zero_is_not_treated_as_missing(tmp_path):
    """0 是断言，不是缺失 —— 状态必须是 zero 且保留数值。"""
    foods = two_foods()
    records, components = write_fixture(tmp_path, foods)
    db = tmp_path / "staging.db"
    result = import_extract(db, records, components, DATASET, [])
    conn = connect(db)
    row = conn.execute(
        """SELECT amount_raw, value_text, value_status FROM nutrient_observation
           WHERE batch_id=? AND value_status='zero'""", (result.batch_id,)).fetchone()
    conn.close()
    assert row["value_text"] == "0.0"
    assert row["value_status"] == "zero"


# ---------------------------------------------------------------- 4. 不误取排名/均值

def test_value_never_comes_from_rank_or_peer_mean(tmp_path):
    """菠菜钙是 66mg，不是排名 31、也不是同类均值 84mg。"""
    records, components = write_fixture(tmp_path, two_foods())
    db = tmp_path / "staging.db"
    result = import_extract(db, records, components, DATASET, [])

    conn = connect(db)
    row = conn.execute(
        """SELECT o.value_text, o.unit, o.rank_raw, o.peer_mean_raw
           FROM nutrient_observation o
           JOIN nutrient_definition d ON d.definition_id=o.definition_id
           JOIN source_food f ON f.source_food_id=o.source_food_id
           WHERE o.batch_id=? AND d.label_raw LIKE '钙%' AND f.source_record_id='473'""",
        (result.batch_id,)).fetchone()
    conn.close()

    assert row["value_text"] == "66"
    assert row["unit"] == "mg"
    # 排名与均值只作对照，单独存放
    assert row["rank_raw"] == "31"
    assert row["peer_mean_raw"] == "84mg"


def test_value_must_match_amount_raw(tmp_path):
    """value 与 amount_raw 不一致（比如误填了均值）→ 明确失败。"""
    foods = two_foods()
    foods[0]["components"][2] = component(
        "矿物质", "钙(Ca)", "66mg", "84", "mg", "reported", "31", "84mg", "L43")
    records, components = write_fixture(tmp_path, foods)
    result = import_extract(tmp_path / "staging.db", records, components, DATASET, [])
    assert result.status == "failed"
    assert result.errors[0]["code"] == "E_VALUE_MISMATCH"


def test_energy_keeps_kj_and_is_not_converted(tmp_path):
    """能量保留 kJ，不在这层自动换算 —— 换算属于对账，不属于导入。"""
    foods = two_foods()
    foods[0]["components"][0] = component(
        "能量与相关成分", "能量(Energy)", "474kJ", "474", "kJ", "reported", "6", "1139kJ", "L28")
    records, components = write_fixture(tmp_path, foods)
    db = tmp_path / "staging.db"
    result = import_extract(db, records, components, DATASET, [])
    conn = connect(db)
    row = conn.execute(
        """SELECT o.value_text, o.unit FROM nutrient_observation o
           JOIN nutrient_definition d ON d.definition_id=o.definition_id
           WHERE o.batch_id=? AND d.label_raw LIKE '能量%'""", (result.batch_id,)).fetchone()
    conn.close()
    assert (row["value_text"], row["unit"]) == ("474", "kJ")


# ---------------------------------------------------------------- 5. 截断/损坏必须失败

def test_truncated_csv_fails_without_partial_batch(tmp_path):
    """截断文件 → 明确失败，库里不留半批数据。"""
    records, components = write_fixture(tmp_path, two_foods())
    lines = components.read_text(encoding="utf-8-sig").splitlines()
    # 砍掉最后一行的后半截：字段数不足
    lines[-1] = lines[-1][: len(lines[-1]) // 2]
    components.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")

    db = tmp_path / "staging.db"
    result = import_extract(db, records, components, DATASET, [])
    assert result.status == "failed"
    assert result.errors[0]["code"] == "E_TRUNCATED"

    conn = connect(db)
    assert conn.execute("SELECT COUNT(*) FROM source_food").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM nutrient_observation").fetchone()[0] == 0
    batch = conn.execute("SELECT status, error_code FROM import_batch").fetchone()
    assert batch["status"] == "failed" and batch["error_code"] == "E_TRUNCATED"
    assert conn.execute("SELECT COUNT(*) FROM import_batch_error").fetchone()[0] >= 1
    conn.close()


def test_missing_column_fails(tmp_path):
    records, components = write_fixture(tmp_path, two_foods())
    lines = components.read_text(encoding="utf-8-sig").splitlines()
    components.write_text("\n".join(lines), encoding="utf-8-sig")
    # 重写表头，去掉 value_status 列
    with open(components, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    rows[0] = [c for c in rows[0] if c != "value_status"]
    rows = [r[: len(rows[0])] for r in rows]
    with open(components, "w", encoding="utf-8-sig", newline="") as handle:
        csv.writer(handle).writerows(rows)

    with pytest.raises(StagingError) as excinfo:
        load_components(components)
    assert excinfo.value.code == "E_MISSING_COLUMN"


def test_csv_row_without_matching_food_fails(tmp_path):
    """长表出现一条没有对应食物的行 → 失败，不能静默丢掉。"""
    foods = two_foods()
    records, components = write_fixture(tmp_path, foods)
    with open(components, "a", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        # 列顺序严格按 REQUIRED_COMPONENT_COLUMNS：16 列
        writer.writerow(["999", "幽灵食物", "https://example.test/999.html",
                         "营养成分（每100克）", "能量与相关成分", "蛋白质(Protein)",
                         "1g", "1", "g", "reported", "", "", "L29", "pending",
                         "web_tool_structured_extract", "0" * 64])

    result = import_extract(tmp_path / "staging.db", records, components, DATASET, [])
    assert result.status == "failed"
    assert result.errors[0]["code"] == "E_ROW_NOT_IN_RECORDS"


def test_missing_rows_for_a_food_fails(tmp_path):
    """某条食物在长表里一行都没有 → 失败（这正是"静默丢行"的形态）。"""
    foods = two_foods()
    records, components = write_fixture(tmp_path, foods)
    with open(components, encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    kept = [r for r in rows if r["source_record_id"] != "435"]
    with open(components, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(REQUIRED_COMPONENT_COLUMNS))
        writer.writeheader()
        writer.writerows(kept)

    result = import_extract(tmp_path / "staging.db", records, components, DATASET, [])
    assert result.status == "failed"
    assert result.errors[0]["code"] == "E_COUNT_MISMATCH"


def test_duplicate_food_in_records_rejected(tmp_path):
    foods = two_foods()
    foods.append(dict(foods[0]))
    records, components = write_fixture(tmp_path, foods)
    result = import_extract(tmp_path / "staging.db", records, components, DATASET, [])
    assert result.status == "failed"
    assert result.errors[0]["code"] == "E_DUPLICATE_FOOD"


# ---------------------------------------------------------------- 6. 内容变化 = 新版本

def test_changed_content_creates_new_version_and_keeps_old(tmp_path):
    """改了文件内容 → 新 content_version，旧观察一条不覆盖。"""
    foods = two_foods()
    records, components = write_fixture(tmp_path, foods, name="v1")
    db = tmp_path / "staging.db"
    first = import_extract(db, records, components, DATASET, [])

    # 改一个值（菠菜钙 66 → 67），生成第二版
    foods[0]["components"][2] = component(
        "矿物质", "钙(Ca)", "67mg", "67", "mg", "reported", "31", "84mg", "L43")
    records2, components2 = write_fixture(tmp_path, foods, name="v2")
    second = import_extract(db, records2, components2, DATASET, [])

    assert second.batch_id != first.batch_id

    conn = connect(db)
    versions = {r["content_version"] for r in conn.execute(
        "SELECT DISTINCT content_version FROM nutrient_observation")}
    assert len(versions) == 2

    old_version = conn.execute(
        "SELECT content_version FROM import_batch WHERE batch_id=?",
        (first.batch_id,)).fetchone()["content_version"]
    old = conn.execute(
        """SELECT o.value_text FROM nutrient_observation o
           JOIN source_food f ON f.source_food_id=o.source_food_id
           JOIN nutrient_definition d ON d.definition_id=o.definition_id
           WHERE f.content_version=? AND f.source_record_id='473' AND d.label_raw LIKE '钙%'""",
        (old_version,)).fetchone()
    conn.close()
    # 旧版本仍是 66，没有被新版本覆盖
    assert old["value_text"] == "66"


def test_rollback_removes_only_that_version(tmp_path):
    foods = two_foods()
    records, components = write_fixture(tmp_path, foods, name="v1")
    db = tmp_path / "staging.db"
    first = import_extract(db, records, components, DATASET, [])

    foods[0]["components"][2] = component(
        "矿物质", "钙(Ca)", "67mg", "67", "mg", "reported", "31", "84mg", "L43")
    records2, components2 = write_fixture(tmp_path, foods, name="v2")
    second = import_extract(db, records2, components2, DATASET, [])

    result = rollback_batch(db, second.batch_id)
    assert result["status"] == "rolled_back"
    assert result["deletedObservations"] == 8

    conn = connect(db)
    remaining = conn.execute("SELECT COUNT(*) FROM nutrient_observation").fetchone()[0]
    assert remaining == 8          # 只剩第一版
    status = conn.execute("SELECT status FROM import_batch WHERE batch_id=?",
                          (second.batch_id,)).fetchone()["status"]
    assert status == "rolled_back"
    conn.close()


# ---------------------------------------------------------------- 7. 全部待审

def test_everything_stays_pending_and_cannot_activate(tmp_path):
    records, components = write_fixture(tmp_path, two_foods())
    db = tmp_path / "staging.db"
    result = import_extract(db, records, components, DATASET, [])

    conn = connect(db)
    bad = conn.execute(
        """SELECT COUNT(*) FROM nutrient_observation
           WHERE batch_id=? AND (review_status<>'pending' OR activation_allowed<>0)""",
        (result.batch_id,)).fetchone()[0]
    assert bad == 0
    obs_id = conn.execute("SELECT observation_id FROM nutrient_observation LIMIT 1").fetchone()[0]
    conn.close()
    assert activation_allowed(db, obs_id) is False


def test_source_record_id_is_not_cfcd_code_nor_local_id(tmp_path):
    """页面 ID 473 既不是 CFCD 编码，也不是本地 foodId —— 三者必须分开且绑定留空。"""
    records, components = write_fixture(tmp_path, two_foods())
    db = tmp_path / "staging.db"
    result = import_extract(db, records, components, DATASET, [])

    conn = connect(db)
    row = conn.execute(
        """SELECT source_record_id, cfcd_food_code, local_food_id, binding_status
           FROM source_food WHERE batch_id=? AND source_record_id='473'""",
        (result.batch_id,)).fetchone()
    conn.close()
    assert row["source_record_id"] == "473"
    assert row["cfcd_food_code"] is None
    assert row["local_food_id"] is None
    assert row["binding_status"] == "unbound"


def test_non_content_definitions_are_flagged(tmp_path):
    """食部是属性、合计是分组合计 —— 都不是独立营养含量。

    `α-TE` **不在此列**：它是维生素E的含量表达，只是当量口径未定。
    上一轮把它归为"非含量项"过强，本轮修正（docs/163）。
    """
    foods = two_foods()
    foods[0]["components"].append(
        component("能量与相关成分", "食部(Edible)", "89%", "89", "%", "reported", "7", "92%", "L26"))
    foods[0]["components"].append(
        component("脂肪酸", "合计(Total)", "—", "", "g", "not_measured", "", "", "L60"))
    records, components = write_fixture(tmp_path, foods)
    db = tmp_path / "staging.db"
    import_extract(db, records, components, DATASET, [])

    conn = connect(db)
    rows = {r["label_raw"]: dict(r) for r in conn.execute(
        "SELECT label_raw, is_nutrient_content, is_group_total, non_content_reason "
        "FROM nutrient_definition")}
    conn.close()
    assert rows["食部(Edible)"]["is_nutrient_content"] == 0
    assert "属性" in rows["食部(Edible)"]["non_content_reason"]
    assert rows["合计(Total)"]["is_nutrient_content"] == 0
    assert rows["合计(Total)"]["is_group_total"] == 1
    # 语义未定 ≠ 不是营养成分
    assert rows["α-TE"]["is_nutrient_content"] == 1


def test_batch_report_records_versions_and_input_hash(tmp_path):
    records, components = write_fixture(tmp_path, two_foods())
    db = tmp_path / "staging.db"
    result = import_extract(db, records, components, DATASET, [])
    report = batch_report(db, result.batch_id)
    assert report["status"] == "ok"
    assert report["schemaVersion"].startswith("food-staging/")
    assert report["inputSha256"]
    assert report["activationAllowed"] == 0
    assert report["counts"] == {"foods": 2, "observations": 8}


# ---------------------------------------------------------------- 8. 迁移不能只看行数

def _old_schema_db(tmp_path):
    """造一个 CHECK 里没有 non_numeric 的旧库。"""
    import sqlite3
    db = tmp_path / "old.db"
    conn = sqlite3.connect(str(db))
    conn.executescript("""
    CREATE TABLE nutrient_observation (
      observation_id TEXT PRIMARY KEY, batch_id TEXT NOT NULL,
      source_food_id TEXT NOT NULL, definition_id TEXT NOT NULL,
      content_version TEXT NOT NULL, amount_raw TEXT, value_text TEXT, unit TEXT,
      value_status TEXT NOT NULL, rank_raw TEXT, peer_mean_raw TEXT,
      source_locator TEXT NOT NULL,
      review_status TEXT NOT NULL DEFAULT 'pending',
      activation_allowed INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
      CHECK (value_status IN ('reported', 'blank', 'not_measured', 'zero'))
    );
    CREATE INDEX idx_obs_food ON nutrient_observation(source_food_id);
    CREATE INDEX idx_obs_version ON nutrient_observation(content_version);
    """)
    for i in range(4):
        conn.execute(
            "INSERT INTO nutrient_observation VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"o{i}", "b", "f", "d", "cv", "1", "1", "g", "reported",
             "", "", "L1", "pending", 0, "t"))
    conn.commit()
    return db, conn


def test_table_digest_detects_silent_value_change(tmp_path):
    """行数不变但内容被改 → 摘要必须变。只看行数会漏掉。"""
    from services.food_staging import table_digest
    db, conn = _old_schema_db(tmp_path)
    n1, d1 = table_digest(conn, "nutrient_observation")
    conn.execute("UPDATE nutrient_observation SET value_text='2' WHERE observation_id='o0'")
    conn.commit()
    n2, d2 = table_digest(conn, "nutrient_observation")
    conn.close()
    assert n1 == n2 == 4
    assert d1 != d2, "行数相同但内容不同，摘要必须不同"


def test_migration_preserves_content_indexes_and_constraints(tmp_path):
    from services.food_staging import extend_value_status
    db, conn = _old_schema_db(tmp_path)
    before = conn.execute(
        "SELECT COUNT(*) FROM nutrient_observation").fetchone()[0]
    report = extend_value_status(conn)

    assert report["changed"] is True
    assert report["rowsBefore"] == report["rowsAfter"] == before
    assert report["contentIdentical"] is True
    assert report["digestBefore"] == report["digestAfter"]
    assert report["checkConstraintPresent"] is True
    assert report["foreignKeyCheck"] == []
    assert set(report["indexes"]) == {"idx_obs_food", "idx_obs_version"}
    conn.close()


def test_migration_is_idempotent(tmp_path):
    from services.food_staging import extend_value_status
    db, conn = _old_schema_db(tmp_path)
    extend_value_status(conn)
    second = extend_value_status(conn)
    assert second["changed"] is False
    assert second["reason"] == "already_extended"
    conn.close()


def test_non_numeric_status_is_accepted_after_migration(tmp_path):
    from services.food_staging import extend_value_status
    db, conn = _old_schema_db(tmp_path)
    extend_value_status(conn)
    conn.execute(
        "INSERT INTO nutrient_observation VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("n1", "b", "f", "d", "cv", "1.00/2.00", "1.00/2.00", None,
         "non_numeric", "", "", "L2", "pending", 0, "t"))
    conn.commit()
    row = conn.execute(
        "SELECT value_status, value_text FROM nutrient_observation "
        "WHERE observation_id='n1'").fetchone()
    conn.close()
    assert row == ("non_numeric", "1.00/2.00")


# ---------------------------------------------------------------- 9. 孤儿先报告再删

def test_orphan_plan_reports_without_deleting(tmp_path):
    """发现孤儿先报告，不自动清。"""
    from services.food_staging import orphan_cleanup_plan, orphan_report
    db = tmp_path / "s.db"
    conn = connect(db)
    init_schema(conn)
    conn.executescript("""
    CREATE TABLE observation_provenance (
      observation_id TEXT PRIMARY KEY, dataset_id TEXT NOT NULL,
      food_nutrient_id TEXT, derivation_code TEXT, derivation_description TEXT,
      data_points INTEGER, median TEXT, lab_method_id TEXT, lab_method_code TEXT,
      lab_method_description TEXT, lab_method_technique TEXT, method_status TEXT,
      source_locator TEXT, note TEXT, basis_kind TEXT, alternate_bases TEXT,
      standard_deviation TEXT, data_category TEXT
    );
    INSERT INTO observation_provenance (observation_id, dataset_id)
    VALUES ('ghost1','x'), ('ghost2','x');
    """)
    conn.commit()
    conn.close()

    plan = orphan_cleanup_plan(db)
    assert plan["total"] == 2
    assert plan["deleted"] is False
    assert plan["requiresConfirmation"] is True
    # 报告之后库里还在
    assert orphan_report(db)["total"] == 2


def test_orphan_cleanup_deletes_only_listed_ids_and_keeps_audit(tmp_path):
    from services.food_staging import (apply_orphan_cleanup, orphan_cleanup_plan,
                                       orphan_report)
    db = tmp_path / "s.db"
    conn = connect(db)
    init_schema(conn)
    conn.executescript("""
    CREATE TABLE observation_provenance (
      observation_id TEXT PRIMARY KEY, dataset_id TEXT NOT NULL,
      food_nutrient_id TEXT, derivation_code TEXT, derivation_description TEXT,
      data_points INTEGER, median TEXT, lab_method_id TEXT, lab_method_code TEXT,
      lab_method_description TEXT, lab_method_technique TEXT, method_status TEXT,
      source_locator TEXT, note TEXT, basis_kind TEXT, alternate_bases TEXT,
      standard_deviation TEXT, data_category TEXT
    );
    INSERT INTO observation_provenance (observation_id, dataset_id)
    VALUES ('ghost1','x'), ('ghost2','x');
    """)
    conn.commit()
    conn.close()

    plan = orphan_cleanup_plan(db)
    # 清单确认之后又冒出一条新孤儿 —— 不应被这次清理带走
    conn = connect(db)
    conn.execute("INSERT INTO observation_provenance (observation_id, dataset_id) "
                 "VALUES ('ghost3','x')")
    conn.commit()
    conn.close()

    audit = tmp_path / "audit" / "orphan-cleanup.json"
    record = apply_orphan_cleanup(db, plan, audit_path=audit, reason="测试清理")
    assert record["deleted"]["observation_provenance"] == 2
    assert audit.exists()
    assert orphan_report(db)["total"] == 1, "清单之外的新孤儿不能被删"
