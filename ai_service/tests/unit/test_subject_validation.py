# -*- coding: utf-8 -*-
"""subject（user_id）入口校验（docs/99 N1）。

`user_id` 决定读谁的数据（长期记忆 / 健康快照 / 饮食记录），是授权边界上的值。

下游有些地方写了 `isinstance(uid, int) and uid > 0` 兜底，但不是所有路径都有 ——
入口统一挡掉，比指望每处都记得校验可靠。

这里只测**类型与范围**；"这个 user_id 是否属于当前 actor"由 Java 认证 +
内部令牌保证，不在这层的职责里。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from main import normalize_user_id  # noqa: E402


def test_accepts_non_negative_int():
    assert normalize_user_id(0) == 0, "0 表示匿名/未登录，不是越权"
    assert normalize_user_id(1) == 1
    assert normalize_user_id(2 ** 31 - 1) == 2 ** 31 - 1


def test_accepts_numeric_string():
    """Java 侧传的是数字，但 JSON 里也可能出现字符串形式的 id。"""
    assert normalize_user_id("42") == 42
    assert normalize_user_id(" 42 ") == 42


def test_rejects_bool():
    """bool 是 int 的子类 —— 不排除的话 True 会被当成 1。"""
    assert normalize_user_id(True) is None
    assert normalize_user_id(False) is None


def test_rejects_negative():
    assert normalize_user_id(-1) is None


def test_rejects_float():
    assert normalize_user_id(1.5) is None
    assert normalize_user_id(1.0) is None


def test_rejects_non_numeric_string():
    for bad in ("abc", "1 OR 1=1", "", " ", "1;DROP", "0x10", "+1", "-1"):
        assert normalize_user_id(bad) is None, f"不该接受：{bad!r}"


def test_rejects_out_of_range():
    assert normalize_user_id(2 ** 31) is None
    assert normalize_user_id(str(2 ** 31)) is None


def test_rejects_other_types():
    for bad in (None, [], {}, [1], {"id": 1}):
        assert normalize_user_id(bad) is None
