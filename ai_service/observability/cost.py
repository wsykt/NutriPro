# -*- coding: utf-8 -*-
"""成本口径：实测 / 估算 / 未知，三者绝不混在一起。

为什么单独一个模块
------------------
"这次请求花了多少"有三个完全不同的答案来源，混用会得出**看起来很精确、
实际上没有依据**的数字：

1. **实测（provider_reported）**：上游返回的 usage 里带 token 数；
2. **估算（estimated）**：本地按字数/规则推算 token 数；
3. **未知（unknown）**：压根没记，或没有可用单价。

历史教训：评测台账里出现过 ``0.205392`` 这样的金额，它是"假设单价 × token"
算出来的估算值，却被当成真实开销复述。本模块的处理原则：

- 单价来自配置（默认**不配置**），配置后金额也只能标 ``basis=assumed_unit_price``；
- 没有单价时 ``amount=None`` + ``status=unknown``，**绝不返回 0**；
- 真实账单单独一张 ``provider_bill`` 表，由 ``record_provider_bill`` 导入，
  与估算分列返回，不合并、不覆盖。

替换成真实账单的口子
--------------------
1. 拿到供应商账单（月度/日度均可）后调用::

       record_provider_bill(
           period_start="2026-11-01", period_end="2026-11-30",
           amount=123.45, currency="CNY", source="deepseek-console",
           note="11 月账单导出",
       )

   或调用 ``POST /api/v1/observability/cost/bill``（同上字段）。
2. 查询 ``GET /api/v1/observability/stats`` 的 ``cost.provider_bill`` 字段，
   它就是账单原文的和，``cost.estimated`` 仅作过程参考。
3. 账单与估算的差额可用于校准单价，但不要把校准后的单价结果写成"实测"。
"""

import sqlite3
from datetime import datetime
from typing import Any, Dict, Optional

_BILL_DDL = """
CREATE TABLE IF NOT EXISTS provider_bill (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    period_start  TEXT NOT NULL,
    period_end    TEXT NOT NULL,
    amount        REAL NOT NULL,
    currency      TEXT NOT NULL DEFAULT 'CNY',
    source        TEXT NOT NULL,
    note          TEXT,
    imported_at   TEXT NOT NULL
)
"""


def _as_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def price_config() -> Dict[str, Any]:
    """读取单价配置。未配置就是 ``None``（不是 0）。"""
    from config.settings import settings

    return {
        "cloud": _as_float(getattr(settings, "CLOUD_PRICE_PER_TOKEN", None)),
        "local": _as_float(getattr(settings, "LOCAL_PRICE_PER_TOKEN", None)),
        "currency": getattr(settings, "COST_CURRENCY", "CNY") or "CNY",
    }


def estimate(local_tokens: int, cloud_tokens: int, *, missing_calls: int = 0,
             token_calls: int = 0,
             token_sources: Optional[Dict[str, int]] = None,
             prices: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """按 token 与配置单价估算成本。

    返回:
        status: known / partial / unknown
            - known   单价齐全、且窗口内没有漏记 token 的模型调用；
            - partial 有单价，但仍有调用漏记 token（金额只是下限）；
            - unknown 无单价或缺 token，``amount`` 一律为 ``None``。
    """
    prices = prices or price_config()
    cloud_price = prices.get("cloud")
    local_price = prices.get("local")
    currency = prices.get("currency") or "CNY"
    sources = token_sources or {}

    base = {
        "currency": currency,
        "cloud_price_per_token": cloud_price,
        "local_price_per_token": local_price,
        "cloud_tokens": int(cloud_tokens or 0),
        "local_tokens": int(local_tokens or 0),
        "token_calls": int(token_calls or 0),
        "missing_calls": int(missing_calls or 0),
        "token_sources": dict(sources),
    }

    # 真正"实测到 0"的条件：有调用、没有漏记、来源是上游 usage、求和为 0。
    measured_zero = (
        int(token_calls or 0) > 0
        and int(missing_calls or 0) == 0
        and int(cloud_tokens or 0) + int(local_tokens or 0) == 0
        and sources.get("provider_reported", 0) > 0
        and not sources.get("estimated")
    )

    if int(token_calls or 0) == 0:
        return {
            **base,
            "status": "unknown",
            "amount": None,
            "basis": "no_token_records",
            "note": "窗口内没有可计价的模型调用记录；不能据此认为成本为 0。",
        }

    if not measured_zero and ((int(cloud_tokens or 0) > 0 and cloud_price is None)
                              or (int(local_tokens or 0) > 0 and local_price is None)):
        return {
            **base,
            "status": "unknown",
            "amount": None,
            "basis": "no_price_configured",
            "note": ("未配置单价（CLOUD_PRICE_PER_TOKEN / LOCAL_PRICE_PER_TOKEN），"
                     "金额未知；不要用 0 代替。"),
        }

    amount = 0.0
    if measured_zero and (cloud_price is None and local_price is None):
        # 上游明确返回 0 token：金额就是 0，与"未知"不是一回事
        amount = 0.0
    else:
        amount = (int(cloud_tokens or 0) * (cloud_price or 0.0)
                  + int(local_tokens or 0) * (local_price or 0.0))

    if int(missing_calls or 0) > 0:
        status = "partial"
        note = ("部分调用没有 token 记账，金额只是下限；"
                "不要把该值当作完整开销。")
    else:
        status = "known"
        note = ("按配置单价 × 已记账 token 估算，单价是假设值，不是供应商账单。")

    return {
        **base,
        "status": status,
        "amount": round(amount, 6),
        "basis": "assumed_unit_price",
        "note": note,
    }


# ----------------------------------------------------------------------
# 真实账单（口子）
# ----------------------------------------------------------------------

def _connect(db_path: str) -> sqlite3.Connection:
    import os
    directory = os.path.dirname(os.path.abspath(db_path))
    if directory:
        os.makedirs(directory, exist_ok=True)
    from utils.sqlite_utils import get_conn
    conn = get_conn(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def record_provider_bill(*, period_start: str, period_end: str, amount: float,
                         currency: str = "CNY", source: str,
                         note: str = "", db_path: str = "./data/trace.db") -> Dict[str, Any]:
    """导入一条真实供应商账单（唯一能称为"真实开销"的数据）。"""
    if not period_start or not period_end or not source:
        raise ValueError("period_start / period_end / source 必填")
    if amount is None or float(amount) < 0:
        raise ValueError("amount 必须是非负数")
    conn = _connect(db_path)
    try:
        conn.execute(_BILL_DDL)
        cursor = conn.execute(
            "INSERT INTO provider_bill (period_start, period_end, amount, currency, "
            "source, note, imported_at) VALUES (?,?,?,?,?,?,?)",
            (period_start, period_end, float(amount), currency or "CNY",
             source, note or "", datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM provider_bill WHERE id=?",
                           (cursor.lastrowid,)).fetchone()
        return dict(row)
    finally:
        conn.close()


def latest_provider_bill(*, since_iso: str, db_path: str = "./data/trace.db"
                         ) -> Optional[Dict[str, Any]]:
    """取窗口内最近导入的一条账单（多条账单由调用方自行核对周期）。"""
    try:
        conn = _connect(db_path)
    except Exception:
        return None
    try:
        # 读路径不建表：统计是高频只读操作，不能因为 DDL 去抢写锁；
        # 账单表由 record_provider_bill 写入时创建。
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_bill'"
        ).fetchone()
        if not exists:
            return None
        row = conn.execute(
            "SELECT * FROM provider_bill WHERE imported_at >= ? "
            "ORDER BY imported_at DESC, id DESC LIMIT 1",
            (since_iso,),
        ).fetchone()
        return dict(row) if row else None
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def summarize(*, cloud_tokens: int, local_tokens: int, missing_calls: int,
              token_calls: int, token_sources: Dict[str, int],
              since_iso: str, db_path: str = "./data/trace.db") -> Dict[str, Any]:
    """汇总成本口径：估算与真实账单并列，永不合并。"""
    estimated = estimate(
        local_tokens, cloud_tokens,
        missing_calls=missing_calls, token_calls=token_calls,
        token_sources=token_sources,
    )
    bill = latest_provider_bill(since_iso=since_iso, db_path=db_path)
    return {
        "estimated": estimated,
        "provider_bill": bill,
        "authoritative": "provider_bill" if bill else "none",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "note": ("estimated 为假设单价估算（非真实开销）；"
                 "provider_bill 为人工导入的供应商账单。"),
    }
