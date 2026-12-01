# -*- coding: utf-8 -*-
"""S1 独立待审层（staging）：把官方摘录落成可追溯、可重放、不覆盖的表（docs/162）。

设计约束（来自本轮要求）
------------------------
1. **六条来源记录 + 186 条成分观察必须真落库**，关系可追溯，不能只建空表
2. **同文件重复导入不重复造记录** —— 批次幂等
3. **空白 / `—` / 零值保持区别** —— 不合并成一个 NULL
4. **含量不得误取排名或同类均值** —— value 只能来自 amount_raw
5. **损坏或截断文件明确失败** —— 全事务回滚，不留无法解释的半批
6. **原文件内容变化生成新版本** —— 观察按 content_version 分开，不覆盖旧的
7. **全部保持待审** —— 不能自动进入正式图表

几个刻意的取舍
--------------
- **不写正式库**：本模块只碰自己的 staging SQLite，不连 health.db。
- **不自动绑定**：`source_record_id` 是站点页面 ID（如 473），
  **既不是 CFCD 食物编码，也不是本地 foodId**。三者分列存放，绑定留人工。
- **数值存文本**：`value_text` 保留原样字符串，避免 float 转换把 `1.80` 变成 `1.8`
  从而掩盖原表的有效位。需要计算时再转。
- **排名与均值单列**：`rank_raw` / `peer_mean_raw` 只是对照信息，
  结构上就不参与 `value` 的取值路径。
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

SCHEMA_VERSION = "food-staging/v1"
IMPORTER_VERSION = "official-extract-importer/v1"

# 允许的取值状态。
# - blank：页面没显示（**不能解释为未检测**）
# - not_measured：显式未检测符号（—/Tr/un）
# - zero：有值且为 0
# - reported：有数值
# - non_numeric：**有内容但不是单一数值**（如 TFDA 的 P/M/S 比值 `1.00/1.69/3.20`）。
#   单列一档，避免被当成 reported 后又被下游当数字解析。
VALUE_STATUSES = ("reported", "blank", "not_measured", "zero", "non_numeric")

# `—` / `Tr` / `un` 这类符号表示"没测/未检出/得不出结果"，与空白不同。
NOT_MEASURED_SYMBOLS = ("—", "–", "-", "Tr", "tr", "TR", "un")

REQUIRED_COMPONENT_COLUMNS = (
    "source_record_id", "food_name_raw", "source_url", "basis_text",
    "component_group", "component_label_raw", "amount_raw", "value", "unit",
    "value_status", "rank_raw", "peer_mean_raw", "source_locator",
    "review_status", "evidence_kind", "capture_sha256",
)

# 非"营养含量"的成分：属性、分组合计
# 注意 `α-TE` **不在**这里：它是维生素E的含量表达，只是当量口径未定（见 docs/163）。
# 上一轮把它归为"非含量项"过强，已修正 —— "语义未定"不等于"不是营养成分"。
NON_CONTENT_LABELS = {
    "食部(Edible)": ("attribute_edible_portion",
                     "食部是可食部比例属性，不是营养成分含量"),
    "合计(Total)": ("group_total",
                    "分组合计，与各分项重复，不能当独立营养素"),
}


class StagingError(Exception):
    """导入失败。带上错误码与定位，便于明确失败而不是半批成功。"""

    def __init__(self, code: str, detail: str, locator: Optional[str] = None):
        super().__init__(f"[{code}] {detail}")
        self.code = code
        self.detail = detail
        self.locator = locator


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------- schema

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

-- 1. 来源数据集（对应 source-registry.json 的一条）
CREATE TABLE IF NOT EXISTS source_dataset (
    dataset_id           TEXT PRIMARY KEY,
    name                 TEXT NOT NULL,
    publisher            TEXT,
    edition              TEXT,           -- 版次；本批 NULL（页面未标）
    release              TEXT,
    url                  TEXT,
    licence              TEXT,
    access_status        TEXT,
    independence_status  TEXT NOT NULL DEFAULT 'unknown',
    created_at           TEXT NOT NULL
);

-- 2. 原件：采集产物。区分"工具转换摘录"与"源站原始字节"
CREATE TABLE IF NOT EXISTS source_artifact (
    artifact_id      TEXT PRIMARY KEY,   -- 文件 sha256
    dataset_id       TEXT NOT NULL REFERENCES source_dataset(dataset_id),
    role             TEXT NOT NULL,      -- tool_transform / export_json / export_csv
    filename         TEXT NOT NULL,
    sha256           TEXT NOT NULL,
    byte_size        INTEGER,
    media_type       TEXT,
    is_raw_http      INTEGER NOT NULL DEFAULT 0,  -- 0 = 工具转换摘录，非源站 HTML
    raw_http_sha256  TEXT,                        -- 本批 NULL
    captured_at      TEXT,
    source_url       TEXT,
    note             TEXT,
    UNIQUE(dataset_id, sha256, role)
);

-- 3. 来源食物记录（按内容版本分开，不覆盖旧版本）
CREATE TABLE IF NOT EXISTS source_food (
    source_food_id    TEXT PRIMARY KEY,
    dataset_id        TEXT NOT NULL REFERENCES source_dataset(dataset_id),
    source_record_id  TEXT NOT NULL,     -- 站点页面 ID（473），**不是** CFCD 编码
    content_version   TEXT NOT NULL,     -- 输入内容 hash 派生
    batch_id          TEXT NOT NULL,
    source_url        TEXT NOT NULL,
    food_name_raw     TEXT NOT NULL,
    basis_text        TEXT,
    basis_mass_g      TEXT,
    edible_basis      TEXT,              -- 本批 NULL：不凭食部%推断已核可食部
    source_version    TEXT,              -- 本批 NULL：版次未知
    cfcd_food_code    TEXT,              -- 原表食物编码；本批 NULL，**不拿页面ID顶替**
    local_food_id     INTEGER,           -- 本地 food 表主键；本批 NULL，不自动绑定
    binding_status    TEXT NOT NULL DEFAULT 'unbound',
    review_status     TEXT NOT NULL DEFAULT 'pending',
    activation_allowed INTEGER NOT NULL DEFAULT 0,
    artifact_id       TEXT REFERENCES source_artifact(artifact_id),
    created_at        TEXT NOT NULL,
    UNIQUE(dataset_id, source_record_id, content_version),
    CHECK (binding_status IN ('unbound', 'suggested', 'confirmed', 'rejected')),
    CHECK (binding_status <> 'confirmed' OR local_food_id IS NOT NULL),
    CHECK (review_status IN ('pending', 'reviewed', 'passed', 'rejected')),
    CHECK (activation_allowed = 0 OR review_status = 'passed')
);

-- 4. 成分定义：保留原始标签，标注哪些不是"营养含量"
CREATE TABLE IF NOT EXISTS nutrient_definition (
    definition_id       TEXT PRIMARY KEY,
    dataset_id          TEXT NOT NULL REFERENCES source_dataset(dataset_id),
    component_group     TEXT,
    label_raw           TEXT NOT NULL,   -- 逐字保留来源标签
    label_normalized    TEXT,            -- 便于比较，不用于展示
    unit_canonical      TEXT,
    is_nutrient_content INTEGER NOT NULL DEFAULT 1,
    non_content_reason  TEXT,
    is_group_total      INTEGER NOT NULL DEFAULT 0,
    definition_version  TEXT NOT NULL,
    note                TEXT,
    created_at          TEXT NOT NULL,
    UNIQUE(dataset_id, label_raw, definition_version)
);

-- 5. 成分观察：原值、单位、缺失状态、行号
CREATE TABLE IF NOT EXISTS nutrient_observation (
    observation_id    TEXT PRIMARY KEY,
    batch_id          TEXT NOT NULL,
    source_food_id    TEXT NOT NULL REFERENCES source_food(source_food_id),
    definition_id     TEXT NOT NULL REFERENCES nutrient_definition(definition_id),
    content_version   TEXT NOT NULL,
    amount_raw        TEXT,              -- 原样文本（含单位/符号）
    value_text        TEXT,              -- 数值文本，保留有效位
    unit              TEXT,
    value_status      TEXT NOT NULL,
    rank_raw          TEXT,              -- 对照信息，**不参与 value 取值**
    peer_mean_raw     TEXT,              -- 对照信息，**不参与 value 取值**
    source_locator    TEXT NOT NULL,     -- L26
    review_status     TEXT NOT NULL DEFAULT 'pending',
    activation_allowed INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL,
    UNIQUE(source_food_id, definition_id, source_locator, content_version),
    CHECK (value_status IN ('reported', 'blank', 'not_measured', 'zero',
                            'non_numeric')),
    CHECK (value_status <> 'blank' OR (value_text IS NULL AND COALESCE(amount_raw, '') = '')),
    CHECK (value_status <> 'reported' OR value_text IS NOT NULL),
    CHECK (review_status IN ('pending', 'reviewed', 'passed', 'rejected')),
    CHECK (activation_allowed = 0 OR review_status = 'passed')
);

-- 6. 批次：输入 hash、导入结果、错误、版本，支持重跑与核对
CREATE TABLE IF NOT EXISTS import_batch (
    batch_id                TEXT PRIMARY KEY,
    dataset_id              TEXT,
    input_sha256            TEXT NOT NULL,
    records_sha256          TEXT,
    components_sha256       TEXT,
    importer_version        TEXT NOT NULL,
    schema_version          TEXT NOT NULL,
    content_version         TEXT NOT NULL,
    status                  TEXT NOT NULL,   -- running / ok / failed / rolled_back
    expected_foods          INTEGER,
    imported_foods          INTEGER,
    expected_observations   INTEGER,
    imported_observations   INTEGER,
    error_code              TEXT,
    error_detail            TEXT,
    started_at              TEXT NOT NULL,
    finished_at             TEXT,
    note                    TEXT,
    CHECK (status IN ('running', 'ok', 'failed', 'rolled_back'))
);

CREATE TABLE IF NOT EXISTS import_batch_error (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id       TEXT NOT NULL REFERENCES import_batch(batch_id),
    stage          TEXT,
    code           TEXT NOT NULL,
    detail         TEXT,
    source_locator TEXT,
    created_at     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_obs_food ON nutrient_observation(source_food_id);
CREATE INDEX IF NOT EXISTS idx_obs_version ON nutrient_observation(content_version);
CREATE INDEX IF NOT EXISTS idx_food_batch ON source_food(batch_id);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)
    conn.commit()


def table_digest(conn: sqlite3.Connection, table: str,
                 columns: Optional[Iterable[str]] = None) -> Tuple[int, str]:
    """整表内容摘要：行数 + 逐行规范化后的 sha256。

    为什么不能只看行数：行数相同但某几行的值被改掉，行数检查完全看不出来。
    """
    if columns is None:
        columns = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
    column_list = ", ".join(columns)
    digest = hashlib.sha256()
    count = 0
    for row in conn.execute(f"SELECT {column_list} FROM {table} ORDER BY 1, 2"):
        digest.update(json.dumps([str(v) if v is not None else None for v in row],
                                 ensure_ascii=False).encode("utf-8"))
        count += 1
    return count, digest.hexdigest()


def extend_value_status(conn: sqlite3.Connection,
                        statuses: Iterable[str] = VALUE_STATUSES) -> Dict:
    """给已有的 `nutrient_observation` 补上新的 value_status 取值。

    SQLite 不能改 CHECK，只能重建表。这是 staging 库，重建是安全的，
    但必须：保留全部行、保留索引、**不改变任何已存数据**。
    幂等：已经包含全部取值时直接返回 `changed=False`。
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='nutrient_observation'"
    ).fetchone()
    if not row:
        return {"changed": False, "reason": "table_not_exists"}

    ddl = row[0]
    if all(f"'{s}'" in ddl for s in statuses):
        return {"changed": False, "reason": "already_extended"}

    columns = [r[1] for r in conn.execute("PRAGMA table_info(nutrient_observation)")]
    before_count, before_digest = table_digest(conn, "nutrient_observation", columns)
    allowed = ", ".join(f"'{s}'" for s in statuses)
    new_check = f"CHECK (value_status IN ({allowed}))"

    start = ddl.index("CHECK (value_status IN (")
    end = ddl.index(")", ddl.index(")", start) + 1) + 1
    new_ddl = ddl[:start] + new_check + ddl[end:]
    new_ddl = new_ddl.replace("CREATE TABLE nutrient_observation",
                              "CREATE TABLE nutrient_observation__new", 1)

    column_list = ", ".join(columns)

    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute(new_ddl)
        conn.execute(
            f"INSERT INTO nutrient_observation__new ({column_list}) "
            f"SELECT {column_list} FROM nutrient_observation")
        conn.execute("DROP TABLE nutrient_observation")
        conn.execute("ALTER TABLE nutrient_observation__new RENAME TO nutrient_observation")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_obs_food "
                     "ON nutrient_observation(source_food_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_obs_version "
                     "ON nutrient_observation(content_version)")
        conn.commit()
    finally:
        conn.execute("PRAGMA foreign_keys = ON")

    after_count, after_digest = table_digest(conn, "nutrient_observation", columns)
    indexes = sorted(r[1] for r in conn.execute(
        "SELECT * FROM sqlite_master WHERE type='index' AND tbl_name='nutrient_observation' "
        "AND name NOT LIKE 'sqlite_%'"))
    fk_problems = conn.execute("PRAGMA foreign_key_check").fetchall()
    ddl_after = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='nutrient_observation'"
    ).fetchone()[0]

    report = {
        "changed": True,
        "rowsBefore": before_count,
        "rowsAfter": after_count,
        "digestBefore": before_digest,
        "digestAfter": after_digest,
        "contentIdentical": before_digest == after_digest,
        "indexes": indexes,
        "foreignKeyCheck": [list(x) for x in fk_problems],
        "checkConstraintPresent": all(f"'{x}'" in ddl_after for x in statuses),
    }

    # 行数相同**不能**证明内容无损；摘要不同就是丢了或改了
    if not report["contentIdentical"]:
        raise RuntimeError(
            f"迁移后内容摘要不一致：{before_digest[:12]} -> {after_digest[:12]}")
    if fk_problems:
        raise RuntimeError(f"迁移后外键校验失败：{fk_problems[:3]}")
    if not report["checkConstraintPresent"]:
        raise RuntimeError("迁移后 CHECK 约束未包含全部取值")
    if not {"idx_obs_food", "idx_obs_version"}.issubset(set(indexes)):
        raise RuntimeError(f"迁移后索引缺失：{indexes}")
    return report


# ---------------------------------------------------------------- parsing

def _parse_amount(amount_raw: str) -> Tuple[Optional[str], Optional[str]]:
    """从原值文本拆出数值与单位。

    只认 `数字 + 单位` 的形式；拆不出就返回 (None, None)，
    **绝不拿排名或均值凑一个数**。
    """
    text = (amount_raw or "").strip()
    if not text:
        return None, None
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([^\s0-9]*)", text)
    if not match:
        return None, None
    return match.group(1), (match.group(2) or None)


def _derive_status(amount_raw: str, declared: str, value_text: Optional[str]) -> str:
    """校验并归一化缺失状态。

    空白、`—`/`Tr`/`un`、`0` 三者必须分开：
    - 空白 = 页面没显示，**不能凭空解释为未检测**
    - 符号 = 未检测/未检出/得不出结果
    - `0` = 有值，且是 0
    """
    raw = (amount_raw or "").strip()
    declared = (declared or "").strip()

    if raw == "":
        if declared != "blank":
            raise StagingError(
                "E_STATUS_CONFLICT",
                f"原值为空但声明的状态是 {declared!r}；空白不能等同于未检测", None)
        if value_text is not None:
            # 空白却带数值：要么是提取错列，要么是状态标错。
            # 无论哪种，都不能悄悄把数值抹掉当空白 —— 那会把错误藏起来。
            raise StagingError(
                "E_STATUS_CONFLICT",
                f"原值为空却带有数值 {value_text!r}；空白行不能携带含量", None)
        return "blank"

    if raw in NOT_MEASURED_SYMBOLS:
        if declared != "not_measured":
            raise StagingError(
                "E_STATUS_CONFLICT",
                f"原值是符号 {raw!r} 但声明的状态是 {declared!r}", None)
        return "not_measured"

    if value_text is None:
        raise StagingError(
            "E_VALUE_UNPARSABLE",
            f"原值 {raw!r} 拆不出数值，且不是已知缺失符号", None)

    try:
        numeric = float(value_text)
    except ValueError:
        raise StagingError("E_VALUE_UNPARSABLE",
                           f"数值 {value_text!r} 不是数字", None)

    expected = "zero" if numeric == 0 else "reported"
    if declared != expected:
        raise StagingError(
            "E_STATUS_CONFLICT",
            f"原值 {raw!r} 推出状态 {expected}，但声明为 {declared!r}", None)
    return expected


def load_components(path: Path) -> List[Dict[str, str]]:
    """读长表 CSV。列缺失、行字段数不符（截断）都明确失败。"""
    path = Path(path)
    if not path.exists():
        raise StagingError("E_INPUT_MISSING", f"找不到文件: {path}")

    try:
        with open(path, encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            header = reader.fieldnames or []
            missing = [c for c in REQUIRED_COMPONENT_COLUMNS if c not in header]
            if missing:
                raise StagingError("E_MISSING_COLUMN",
                                   f"缺少必需列: {missing}", str(path))
            rows: List[Dict[str, str]] = []
            for index, row in enumerate(reader, start=2):
                # 字段数不符的两种表现都要抓：
                #   多出分隔符 → 出现 None 键；被截断 → 值补 None
                # 空白字段读出来是 ''，不是 None，所以这里不会误判正常空值。
                if None in row or any(value is None for value in row.values()):
                    raise StagingError(
                        "E_TRUNCATED",
                        f"第 {index} 行字段数与表头不符（疑似截断或多出分隔符）",
                        f"csv:line{index}")
                rows.append(row)
    except UnicodeDecodeError as exc:
        raise StagingError("E_COMPONENTS_PARSE", f"编码错误: {exc}", str(path))

    if not rows:
        raise StagingError("E_COMPONENTS_EMPTY", "长表没有任何数据行", str(path))
    return rows


def load_records(path: Path) -> List[Dict]:
    path = Path(path)
    if not path.exists():
        raise StagingError("E_INPUT_MISSING", f"找不到文件: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise StagingError("E_RECORDS_PARSE", f"JSON 解析失败: {exc}", str(path))

    if isinstance(data, dict):
        data = data.get("records", [])
    if not isinstance(data, list) or not data:
        raise StagingError("E_RECORDS_EMPTY", "records.json 没有记录", str(path))

    seen = set()
    for item in data:
        for key in ("source_record_id", "source_url", "food_name_raw"):
            if not item.get(key):
                raise StagingError("E_RECORD_INCOMPLETE",
                                   f"记录缺少 {key}: {item!r}"[:200], str(path))
        record_id = str(item["source_record_id"])
        if record_id in seen:
            raise StagingError("E_DUPLICATE_FOOD",
                               f"来源记录 {record_id} 重复出现", record_id)
        seen.add(record_id)
    return data


# ---------------------------------------------------------------- import

@dataclass
class ImportResult:
    batch_id: str
    status: str
    replayed: bool
    foods: int
    observations: int
    errors: List[Dict[str, str]]

    def as_dict(self) -> Dict:
        return {
            "batchId": self.batch_id,
            "status": self.status,
            "replayed": self.replayed,
            "foods": self.foods,
            "observations": self.observations,
            "errors": self.errors,
        }


def _definition_id(dataset_id: str, label_raw: str) -> str:
    return f"{dataset_id}:{label_raw}"


def _batch_id(input_sha: str) -> str:
    return hashlib.sha256(
        f"{SCHEMA_VERSION}|{IMPORTER_VERSION}|{input_sha}".encode("utf-8")
    ).hexdigest()[:20]


def import_extract(db_path: Path,
                   records_path: Path,
                   components_path: Path,
                   dataset: Dict,
                   artifacts: Optional[Iterable[Dict]] = None) -> ImportResult:
    """把一次摘录导入 staging。

    幂等：输入 hash + 导入器版本 + schema 版本一致时，直接返回已有批次，不重复造记录。
    原子：任何一步失败都整体回滚，批次记为 failed 并留错误明细 —— 不留半批。
    """
    records_path = Path(records_path)
    components_path = Path(components_path)

    records_sha = sha256_file(records_path)
    components_sha = sha256_file(components_path)
    input_sha = hashlib.sha256(f"{records_sha}|{components_sha}".encode("utf-8")).hexdigest()
    content_version = f"cv-{input_sha[:12]}"
    batch_id = _batch_id(input_sha)

    conn = connect(db_path)
    init_schema(conn)

    existing = conn.execute(
        "SELECT status, imported_foods, imported_observations FROM import_batch WHERE batch_id=?",
        (batch_id,)).fetchone()
    if existing and existing["status"] == "ok":
        # 同文件再导一次：不重复造记录
        result = ImportResult(batch_id, "ok", True,
                              existing["imported_foods"],
                              existing["imported_observations"], [])
        conn.close()
        return result

    started = _now()
    conn.execute(
        """INSERT OR REPLACE INTO import_batch
           (batch_id, dataset_id, input_sha256, records_sha256, components_sha256,
            importer_version, schema_version, content_version, status, started_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (batch_id, dataset["dataset_id"], input_sha, records_sha, components_sha,
         IMPORTER_VERSION, SCHEMA_VERSION, content_version, "running", started))
    conn.commit()

    try:
        records = load_records(records_path)
        rows = load_components(components_path)

        # ---- 行与记录的关系必须闭合：不能有 CSV 行找不到对应食物（静默丢行） ----
        record_by_id = {str(r["source_record_id"]): r for r in records}
        rows_by_record: Dict[str, List[Dict[str, str]]] = {}
        for row in rows:
            rid = str(row["source_record_id"])
            if rid not in record_by_id:
                raise StagingError(
                    "E_ROW_NOT_IN_RECORDS",
                    f"长表行指向不存在的来源记录 {rid}", row.get("source_locator"))
            rows_by_record.setdefault(rid, []).append(row)

        missing_rows = [rid for rid in record_by_id if rid not in rows_by_record]
        if missing_rows:
            raise StagingError(
                "E_COUNT_MISMATCH",
                f"这些来源记录在长表里一行都没有（疑似丢行）: {missing_rows}", None)

        # ---- 记录内的 components 必须与长表逐项一致 ----
        expected_total = 0
        for rid, record in record_by_id.items():
            in_json = record.get("components") or []
            expected_total += len(in_json)
            if len(in_json) != len(rows_by_record[rid]):
                raise StagingError(
                    "E_COUNT_MISMATCH",
                    f"记录 {rid}: JSON 里 {len(in_json)} 项，长表 {len(rows_by_record[rid])} 行",
                    rid)
            json_keys = sorted((c.get("component_label_raw"), c.get("source_locator"))
                               for c in in_json)
            csv_keys = sorted((r["component_label_raw"], r["source_locator"])
                              for r in rows_by_record[rid])
            if json_keys != csv_keys:
                diff = set(json_keys) ^ set(csv_keys)
                raise StagingError(
                    "E_ROW_NOT_IN_RECORDS",
                    f"记录 {rid}: JSON 与长表的 (标签,行号) 不一致，差异 {sorted(diff)[:4]}",
                    rid)
        if expected_total != len(rows):
            raise StagingError(
                "E_COUNT_MISMATCH",
                f"期望 {expected_total} 条成分，长表实际 {len(rows)} 条", None)

        # ---- 写来源数据集 ----
        conn.execute(
            """INSERT INTO source_dataset
               (dataset_id, name, publisher, edition, release, url, licence,
                access_status, independence_status, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(dataset_id) DO UPDATE SET
                 name=excluded.name, licence=excluded.licence,
                 access_status=excluded.access_status,
                 independence_status=excluded.independence_status""",
            (dataset["dataset_id"], dataset.get("name", ""), dataset.get("publisher"),
             dataset.get("edition"), dataset.get("release"), dataset.get("url"),
             dataset.get("licence"), dataset.get("access_status"),
             dataset.get("independence_status", "unknown"), _now()))

        # ---- 写原件 ----
        artifact_ids: Dict[str, str] = {}
        for artifact in (artifacts or []):
            sha = artifact["sha256"]
            conn.execute(
                """INSERT INTO source_artifact
                   (artifact_id, dataset_id, role, filename, sha256, byte_size,
                    media_type, is_raw_http, raw_http_sha256, captured_at,
                    source_url, note)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(dataset_id, sha256, role) DO NOTHING""",
                (sha, dataset["dataset_id"], artifact["role"], artifact["filename"],
                 sha, artifact.get("byte_size"), artifact.get("media_type"),
                 1 if artifact.get("is_raw_http") else 0,
                 artifact.get("raw_http_sha256"), artifact.get("captured_at"),
                 artifact.get("source_url"), artifact.get("note")))
            artifact_ids[artifact["role"]] = sha

        # ---- 写食物记录 ----
        for rid, record in record_by_id.items():
            source_food_id = f"{dataset['dataset_id']}:{rid}:{content_version}"
            conn.execute(
                """INSERT INTO source_food
                   (source_food_id, dataset_id, source_record_id, content_version,
                    batch_id, source_url, food_name_raw, basis_text, basis_mass_g,
                    edible_basis, source_version, cfcd_food_code, local_food_id,
                    binding_status, review_status, activation_allowed, artifact_id,
                    created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(dataset_id, source_record_id, content_version) DO NOTHING""",
                (source_food_id, dataset["dataset_id"], rid, content_version,
                 batch_id, record["source_url"], record["food_name_raw"],
                 record.get("basis_text"), record.get("basis_mass_g"),
                 record.get("edible_basis"), record.get("source_version"),
                 None,                       # cfcd_food_code：不拿页面 ID 顶替
                 None,                       # local_food_id：不自动绑定
                 "unbound", "pending", 0,
                 artifact_ids.get("tool_transform"), _now()))

        # ---- 写成分定义 ----
        for row in rows:
            label = row["component_label_raw"]
            definition_id = _definition_id(dataset["dataset_id"], label)
            reason = NON_CONTENT_LABELS.get(label)
            is_content = 0 if reason else 1
            unit = (row.get("unit") or "").strip() or None
            conn.execute(
                """INSERT INTO nutrient_definition
                   (definition_id, dataset_id, component_group, label_raw,
                    label_normalized, unit_canonical, is_nutrient_content,
                    non_content_reason, is_group_total, definition_version,
                    note, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(dataset_id, label_raw, definition_version) DO NOTHING""",
                (definition_id, dataset["dataset_id"], row.get("component_group"),
                 label, re.sub(r"\(.*?\)", "", label).strip(), unit,
                 is_content, reason[1] if reason else None,
                 1 if label == "合计(Total)" else 0, "v1",
                 reason[0] if reason else None, _now()))

        # ---- 写成分观察 ----
        imported_obs = 0
        for row in rows:
            rid = str(row["source_record_id"])
            label = row["component_label_raw"]
            amount_raw = row.get("amount_raw") or ""
            declared = row.get("value_status") or ""
            value_text = (row.get("value") or "").strip() or None

            status = _derive_status(amount_raw, declared, value_text)
            parsed_value, parsed_unit = _parse_amount(amount_raw)
            if status in ("reported", "zero"):
                # value 必须与 amount_raw 拆出来的数值一致 —— 不能是排名或均值
                if parsed_value is None or value_text is None:
                    raise StagingError(
                        "E_VALUE_UNPARSABLE",
                        f"{rid}/{label}: 原值 {amount_raw!r} 拆不出数值",
                        row.get("source_locator"))
                if float(parsed_value) != float(value_text):
                    raise StagingError(
                        "E_VALUE_MISMATCH",
                        f"{rid}/{label}: value={value_text} 与 amount_raw={amount_raw!r} 不一致"
                        f"（可能误取了排名或同类均值）",
                        row.get("source_locator"))
            else:
                # 空白/未检测一律没有数值，不允许留下 0 或别的数字
                value_text = None
                parsed_value = None

            unit = (row.get("unit") or "").strip() or parsed_unit
            source_food_id = f"{dataset['dataset_id']}:{rid}:{content_version}"
            definition_id = _definition_id(dataset["dataset_id"], label)
            observation_id = hashlib.sha256(
                f"{source_food_id}|{definition_id}|{row['source_locator']}|{content_version}"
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
                 content_version, amount_raw, value_text, unit, status,
                 row.get("rank_raw") or None, row.get("peer_mean_raw") or None,
                 row["source_locator"], "pending", 0, _now()))
            imported_obs += 1

        conn.execute(
            """UPDATE import_batch
               SET status='ok', expected_foods=?, imported_foods=?,
                   expected_observations=?, imported_observations=?,
                   finished_at=?, note=?
               WHERE batch_id=?""",
            (len(record_by_id), len(record_by_id), expected_total, imported_obs,
             _now(),
             "工具转换摘录；源站 HTML hash 为空；全部 pending",
             batch_id))
        conn.commit()
        return ImportResult(batch_id, "ok", False, len(record_by_id),
                            imported_obs, [])

    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        code = getattr(exc, "code", "E_UNEXPECTED")
        detail = getattr(exc, "detail", str(exc))
        locator = getattr(exc, "locator", None)
        # 回滚后单独记失败批次：不能留下"跑了一半没人知道"的状态
        conn.execute(
            """UPDATE import_batch
               SET status='failed', error_code=?, error_detail=?, finished_at=?,
                   imported_foods=0, imported_observations=0
               WHERE batch_id=?""",
            (code, detail[:500], _now(), batch_id))
        conn.execute(
            """INSERT INTO import_batch_error
               (batch_id, stage, code, detail, source_locator, created_at)
               VALUES (?,?,?,?,?,?)""",
            (batch_id, "import", code, detail[:500], locator, _now()))
        conn.commit()
        errors = [{"code": code, "detail": detail, "locator": locator}]
        conn.close()
        return ImportResult(batch_id, "failed", False, 0, 0, errors)

    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- verify

def verify_batch(db_path: Path, batch_id: str,
                 records_path: Path, components_path: Path) -> Dict:
    """把库里的行与原始文件逐项对账。

    这不是"数一数够不够"，而是逐行比：原值、数值、单位、状态、行号、排名、均值。
    任何一项不一致都要报出来，**不静默通过**。
    """
    conn = connect(db_path)
    init_schema(conn)

    batch = conn.execute("SELECT * FROM import_batch WHERE batch_id=?",
                         (batch_id,)).fetchone()
    if not batch:
        conn.close()
        return {"ok": False, "reason": "batch_not_found", "batchId": batch_id}

    content_version = batch["content_version"]
    dataset_id = batch["dataset_id"]

    rows = load_components(components_path)
    mismatches: List[Dict[str, str]] = []

    db_rows = conn.execute(
        """SELECT o.source_locator, o.amount_raw, o.value_text, o.unit,
                  o.value_status, o.rank_raw, o.peer_mean_raw,
                  f.source_record_id, d.label_raw
           FROM nutrient_observation o
           JOIN source_food f ON f.source_food_id = o.source_food_id
           JOIN nutrient_definition d ON d.definition_id = o.definition_id
           WHERE o.content_version=?""", (content_version,)).fetchall()
    index = {(r["source_record_id"], r["label_raw"], r["source_locator"]): r
             for r in db_rows}

    if len(db_rows) != len(rows):
        mismatches.append({"kind": "count",
                           "detail": f"文件 {len(rows)} 行，库内 {len(db_rows)} 行"})

    file_keys = set()
    for row in rows:
        key = (str(row["source_record_id"]), row["component_label_raw"],
               row["source_locator"])
        file_keys.add(key)
        db_row = index.get(key)
        if db_row is None:
            mismatches.append({"kind": "missing_in_db",
                               "detail": f"{key} 在库里找不到（丢行）"})
            continue

        status = row.get("value_status")
        expected_value = (row.get("value") or "").strip() or None
        if status in ("blank", "not_measured"):
            # 缺失行在库里不允许留下任何数值 —— 空白不能变成 0
            if db_row["value_text"] is not None:
                mismatches.append({"kind": "value_leak",
                                   "detail": f"{key} 状态={status} 却存了数值 "
                                             f"{db_row['value_text']!r}"})
            expected_value = None

        expected = {
            "amount_raw": (row.get("amount_raw") or ""),
            "value_text": expected_value,
            "unit": ((row.get("unit") or "").strip() or None),
            "value_status": status,
            "rank_raw": (row.get("rank_raw") or None),
            "peer_mean_raw": (row.get("peer_mean_raw") or None),
        }
        for column, want in expected.items():
            got = db_row[column]
            if (want or None) != (got or None):
                mismatches.append({"kind": column,
                                   "detail": f"{key}: 文件={want!r} 库={got!r}"})

    for key in index:
        if key not in file_keys:
            mismatches.append({"kind": "extra_in_db",
                               "detail": f"{key} 在文件里找不到（多出行）"})

    food_count = conn.execute(
        "SELECT COUNT(*) AS n FROM source_food WHERE batch_id=?", (batch_id,)).fetchone()["n"]
    expected_foods = len(load_records(records_path))
    if food_count != expected_foods:
        mismatches.append({"kind": "food_count",
                           "detail": f"文件 {expected_foods} 条食物，库内 {food_count} 条"})

    pending = conn.execute(
        """SELECT COUNT(*) AS n FROM nutrient_observation
           WHERE content_version=? AND (review_status<>'pending' OR activation_allowed<>0)""",
        (content_version,)).fetchone()["n"]
    if pending:
        mismatches.append({"kind": "not_pending",
                           "detail": f"{pending} 条观察不是 pending 或被允许启用"})

    conn.close()
    return {
        "ok": not mismatches,
        "batchId": batch_id,
        "contentVersion": content_version,
        "datasetId": dataset_id,
        "fileRows": len(rows),
        "dbRows": len(db_rows),
        "foods": food_count,
        "mismatches": mismatches[:50],
        "mismatchCount": len(mismatches),
    }


# ---------------------------------------------------------------- report / rollback

def batch_report(db_path: Path, batch_id: str) -> Dict:
    conn = connect(db_path)
    init_schema(conn)
    batch = conn.execute("SELECT * FROM import_batch WHERE batch_id=?",
                         (batch_id,)).fetchone()
    if not batch:
        conn.close()
        return {"batchId": batch_id, "status": "not_found"}

    cv = batch["content_version"]
    status_counts = {r["value_status"]: r["n"] for r in conn.execute(
        """SELECT value_status, COUNT(*) AS n FROM nutrient_observation
           WHERE content_version=? GROUP BY value_status""", (cv,))}
    non_content = conn.execute(
        """SELECT COUNT(*) AS n FROM nutrient_observation o
           JOIN nutrient_definition d ON d.definition_id=o.definition_id
           WHERE o.content_version=? AND d.is_nutrient_content=0""", (cv,)).fetchone()["n"]
    foods = [dict(r) for r in conn.execute(
        """SELECT source_food_id, source_record_id, food_name_raw, basis_text,
                  edible_basis, source_version, cfcd_food_code, local_food_id,
                  binding_status, review_status, activation_allowed
           FROM source_food WHERE batch_id=? ORDER BY source_record_id""", (batch_id,))]
    errors = [dict(r) for r in conn.execute(
        "SELECT stage, code, detail, source_locator FROM import_batch_error WHERE batch_id=?",
        (batch_id,))]

    conn.close()
    return {
        "batchId": batch["batch_id"],
        "status": batch["status"],
        "schemaVersion": batch["schema_version"],
        "importerVersion": batch["importer_version"],
        "contentVersion": cv,
        "inputSha256": batch["input_sha256"],
        "startedAt": batch["started_at"],
        "finishedAt": batch["finished_at"],
        "counts": {
            "foods": batch["imported_foods"],
            "observations": batch["imported_observations"],
        },
        "valueStatusBreakdown": status_counts,
        "nonContentObservations": non_content,
        "foods": foods,
        "errors": errors,
        "activationAllowed": sum(f["activation_allowed"] for f in foods),
    }


def rollback_batch(db_path: Path, batch_id: str) -> Dict:
    """回退一个批次：只删这个 content_version 的行，别的版本不动。"""
    conn = connect(db_path)
    init_schema(conn)
    batch = conn.execute("SELECT * FROM import_batch WHERE batch_id=?",
                         (batch_id,)).fetchone()
    if not batch:
        conn.close()
        return {"batchId": batch_id, "status": "not_found"}

    cv = batch["content_version"]
    other = conn.execute(
        "SELECT COUNT(*) AS n FROM source_food WHERE content_version=? AND batch_id<>?",
        (cv, batch_id)).fetchone()["n"]
    if other:
        # 同一内容被别的批次引用，删了会连累它 —— 明确拒绝，不悄悄删
        conn.close()
        return {"batchId": batch_id, "status": "refused",
                "reason": "该内容版本被其他批次引用，需先处理那些批次"}

    # 先清依赖行，否则回滚后会留下孤儿（provenance / 属性 / 外部编码）
    for table, key, parent in (
            ("observation_provenance", "observation_id", "nutrient_observation"),
            ("source_food_attribute", "source_food_id", "source_food"),
            ("source_food_external_id", "source_food_id", "source_food")):
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,)).fetchone()
        if not exists:
            continue
        conn.execute(
            f"DELETE FROM {table} WHERE {key} IN "
            f"(SELECT {key} FROM {parent} WHERE content_version=?)", (cv,))

    obs = conn.execute("DELETE FROM nutrient_observation WHERE content_version=?",
                       (cv,)).rowcount
    foods = conn.execute("DELETE FROM source_food WHERE content_version=?", (cv,)).rowcount
    conn.execute("UPDATE import_batch SET status='rolled_back' WHERE batch_id=?",
                 (batch_id,))
    conn.commit()
    conn.close()
    return {"batchId": batch_id, "status": "rolled_back",
            "deletedObservations": obs, "deletedFoods": foods}


def orphan_report(db_path: Path) -> Dict:
    """检查有没有孤儿行：回滚没清干净的迹象。

    孤儿本身不报错，但会让"已回滚"看起来像"还有数据"，必须能查出来。
    """
    conn = connect(db_path)
    checks = {
        "observation_provenance": (
            "observation_provenance p", "p.observation_id", "nutrient_observation o",
            "o.observation_id"),
        "source_food_attribute": (
            "source_food_attribute a", "a.source_food_id", "source_food f",
            "f.source_food_id"),
        "source_food_external_id": (
            "source_food_external_id e", "e.source_food_id", "source_food f",
            "f.source_food_id"),
    }
    result = {}
    for name, (table, key, parent, parent_key) in checks.items():
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (name,)).fetchone()
        if not exists:
            continue
        result[name] = conn.execute(
            f"SELECT COUNT(*) FROM {table} LEFT JOIN {parent} "
            f"ON {parent_key} = {key} WHERE {parent_key} IS NULL").fetchone()[0]
    conn.close()
    result["total"] = sum(result.values())
    return result


def orphan_cleanup_plan(db_path: Path) -> Dict:
    """列出孤儿明细，**不删除**。

    政策：发现孤儿先报告。孤儿可能是"仍需调查的记录"，
    自动清掉会把证据一起清掉。
    """
    conn = connect(db_path)
    checks = {
        "observation_provenance": (
            "observation_provenance p", "p.observation_id", "nutrient_observation o",
            "o.observation_id", "p.observation_id"),
        "source_food_attribute": (
            "source_food_attribute a", "a.source_food_id", "source_food f",
            "f.source_food_id", "a.source_food_id"),
        "source_food_external_id": (
            "source_food_external_id e", "e.source_food_id", "source_food f",
            "f.source_food_id", "e.source_food_id"),
    }
    plan: Dict[str, List[str]] = {}
    for name, (table, key, parent, parent_key, select) in checks.items():
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (name,)).fetchone()
        if not exists:
            continue
        ids = [r[0] for r in conn.execute(
            f"SELECT {select} FROM {table} LEFT JOIN {parent} "
            f"ON {parent_key} = {key} WHERE {parent_key} IS NULL")]
        if ids:
            plan[name] = ids
    conn.close()
    return {
        "requiresConfirmation": True,
        "deleted": False,
        "counts": {k: len(v) for k, v in plan.items()},
        "total": sum(len(v) for v in plan.values()),
        "ids": plan,
        "note": ("孤儿先报告、不自动清；确认无用后再用 apply_orphan_cleanup 按此清单删除"),
    }


def apply_orphan_cleanup(db_path: Path, plan: Dict,
                         audit_path: Optional[Path] = None,
                         reason: str = "") -> Dict:
    """按**已确认的清单**删除孤儿，并留下删除记录。

    只删清单里列出的 id，不做"重新扫描再删"—— 那样会删掉清单之外的新孤儿。
    """
    conn = connect(db_path)
    deleted: Dict[str, int] = {}
    for table, ids in (plan.get("ids") or {}).items():
        if not ids:
            continue
        placeholders = ", ".join("?" for _ in ids)
        column = ("observation_id" if table == "observation_provenance"
                  else "source_food_id")
        deleted[table] = conn.execute(
            f"DELETE FROM {table} WHERE {column} IN ({placeholders})", ids).rowcount
    conn.commit()
    remaining = orphan_report(db_path)
    conn.close()

    record = {
        "appliedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00"),
        "reason": reason,
        "plannedCounts": plan.get("counts"),
        "deleted": deleted,
        "remainingOrphans": remaining,
    }
    if audit_path:
        Path(audit_path).parent.mkdir(parents=True, exist_ok=True)
        Path(audit_path).write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def activation_allowed(db_path: Path, observation_id: str) -> bool:
    """观察能否进入正式用途。本层一律 False —— 待审就是待审。"""
    conn = connect(db_path)
    row = conn.execute(
        "SELECT review_status, activation_allowed FROM nutrient_observation WHERE observation_id=?",
        (observation_id,)).fetchone()
    conn.close()
    if not row:
        return False
    return row["review_status"] == "passed" and row["activation_allowed"] == 1
