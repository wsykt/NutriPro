# -*- coding: utf-8 -*-
"""F02 历史执行状态持久化（docs/126）。

要钉住的三件事：
  F02-T1 正常/降级/正常三轮后重载 → 三条状态逐一一致
  F02-T2 旧历史无字段 → unknown，**不显示已验证正常**
  列表与单条返回一致结构
"""

import json
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from conversation.turn_store import TurnStore  # noqa: E402


@pytest.fixture()
def ts():
    return TurnStore(db_path=tempfile.mktemp(suffix=".db"))


def _degraded():
    return {"mode": "rule_fallback", "degraded": True, "reason_code": "MODEL_UNAVAILABLE"}


def _normal():
    return {"mode": "normal", "degraded": False, "reason_code": ""}


def test_three_rounds_keep_own_state(ts):
    """F02-T1：正常 → 降级 → 正常，三轮各自保留，重载后逐一一致。"""
    conv = "c-three"
    ts.append(conv, "user", "问1")
    ts.append(conv, "assistant", "答1", execution=_normal())
    ts.append(conv, "user", "问2")
    ts.append(conv, "assistant", "答2", execution=_degraded())
    ts.append(conv, "user", "问3")
    ts.append(conv, "assistant", "答3", execution=_normal())

    turns = ts.list_all(conv)
    assistants = [t for t in turns if t["role"] == "assistant"]
    assert [t["execution_status"] for t in assistants] == ["normal", "degraded", "normal"]
    # 内容也要对得上，不能只是状态对
    assert [t["content"] for t in assistants] == ["答1", "答2", "答3"]


def test_legacy_row_is_unknown_not_normal(ts):
    """F02-T2：旧行没有 execution 字段 → unknown。

    把"没记录"当成"正常"，等于给旧数据盖上"已验证正常"的章。
    """
    conv = "c-legacy"
    ts.append(conv, "assistant", "老回答")   # 不传 execution，模拟旧数据
    turns = ts.list_all(conv)
    assert turns[0]["execution_status"] == "unknown"
    assert turns[0]["execution"] is None


def test_list_and_single_agree(ts):
    """列表和单条必须返回同一结构 —— 否则前端要写两套解析。"""
    conv = "c-consistency"
    ts.append(conv, "user", "问")
    seq = ts.append(conv, "assistant", "答", execution=_degraded())

    single = ts.get(conv, seq)
    listed = [t for t in ts.list_all(conv) if t["seq"] == seq][0]
    assert single == listed
    assert single["execution_status"] == "degraded"
    assert single["execution"]["reason_code"] == "MODEL_UNAVAILABLE"


def test_corrupted_execution_json_is_unknown(ts):
    """execution_json 是坏 JSON 时按 unknown 处理，不能让整次回溯 500。"""
    conv = "c-bad"
    seq = ts.append(conv, "assistant", "答")
    import sqlite3
    conn = sqlite3.connect(ts.db_path)
    try:
        conn.execute("UPDATE answer_turns SET execution_json='{not json' "
                     "WHERE conversation_id=? AND seq=?", (conv, seq))
        conn.commit()
    finally:
        conn.close()
    t = ts.get(conv, seq)
    assert t["execution_status"] == "unknown"
    assert t["execution"] is None


def test_user_turn_has_no_execution(ts):
    """用户轮不该有执行状态（那是回答的属性）。"""
    conv = "c-user"
    ts.append(conv, "user", "问")
    t = ts.list_all(conv)[0]
    assert t["execution"] is None
    assert t["execution_status"] == "unknown"
