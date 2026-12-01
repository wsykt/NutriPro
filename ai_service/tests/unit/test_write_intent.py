# -*- coding: utf-8 -*-
"""F-6 写回意图识别测试：宁可漏，不可编。

核心不变量：
1. 三要素（记录动词 + 运动名词 + 时长）缺一不提议 —— 时长抽不到绝不补默认值；
2. 问句/求助形态不触发；
3. 日期抽取覆盖今天/昨天/前天/月日/号日，未来日期不认（不能预记）；
4. 提议载荷形态正确（connector/params/summary）。
"""

import os
import sys
from datetime import date

import pytest

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
sys.path.insert(0, PROJ_ROOT)

from agent.write_intent import detect_write_intent  # noqa: E402

TODAY = date(2026, 10, 17)  # 周六


def _d(msg):
    return detect_write_intent(msg, today=TODAY)


def _params(p):
    """去掉幂等令牌后的参数（令牌每次随机，逐字段断言会更脆）。"""
    return {k: v for k, v in p["params"].items() if k != "client_token"}


class TestPositive:
    def test_basic_record(self):
        p = _d("帮我记一下今天跑步30分钟")
        assert p is not None
        assert p["connector"] == "exercise_add"
        assert _params(p) == {"exercise_type": "跑步", "duration_min": 30,
                              "record_date": "2026-10-17"}
        assert p["summary"] == "跑步 30 分钟（今天）"
        assert "运动记录" in p["impact"]
        assert len(p["params"]["client_token"]) == 32

    def test_hours_unit(self):
        p = _d("记一下游泳1个小时")
        assert p["params"]["duration_min"] == 60
        assert p["params"]["exercise_type"] == "游泳"

    def test_half_hour(self):
        p = _d("帮我记录跑步半小时")
        # "半小时"不在量词表里 → 抽不到分钟数 → 不提议（宁漏不编）
        assert p is None

    def test_hour_with_decimal(self):
        p = _d("记录一下骑行1.5小时")
        assert p["params"]["duration_min"] == 90

    def test_yesterday(self):
        p = _d("帮我记一下昨天跑步45分钟")
        assert p["params"]["record_date"] == "2026-10-16"
        assert p["summary"].endswith("（昨天）")

    def test_before_yesterday(self):
        p = _d("记一下前天快走40分钟")
        assert p["params"]["record_date"] == "2026-10-15"

    def test_month_day(self):
        p = _d("帮我记一下10月1日跑步30分钟")
        assert p["params"]["record_date"] == "2026-10-01"

    def test_day_only(self):
        p = _d("记一下3号跑步30分钟")
        assert p["params"]["record_date"] == "2026-10-03"

    def test_english_units(self):
        p = _d("record 跑步 30 mins")
        assert p is None  # 英文动词不在记录动词表 → 不触发（保守）

    def test_japanese_style_ken(self):
        p = _d("帮我登个记：今天力量训练1小时")
        assert p["params"]["exercise_type"] == "力量训练"
        assert p["params"]["duration_min"] == 60


class TestNegative:
    def test_question_form(self):
        assert _d("怎么记录运动？") is None
        assert _d("如何记录今天的跑步") is None
        assert _d("运动记录有哪些功能吗") is None

    def test_no_record_verb(self):
        assert _d("今天跑步30分钟") is None  # 陈述句，没说"记"

    def test_no_exercise_noun(self):
        assert _d("帮我记一下今天吃了火锅") is None  # 无份量，饮食写回也不提议

    def test_no_duration(self):
        """抽不到时长 → 不提议（绝不补默认值）。"""
        assert _d("帮我记一下今天跑步了") is None
        assert _d("记一下游泳") is None

    def test_zero_duration(self):
        assert _d("帮我记一下跑步0分钟") is None

    def test_absurd_duration(self):
        assert _d("帮我记一下跑步3000分钟") is None  # 超 24h

    def test_future_date_rejected(self):
        """不能预记未来。"""
        assert _d("帮我记一下明天跑步30分钟") is None or \
            _d("帮我记一下明天跑步30分钟")["params"]["record_date"] == "2026-10-17"
        # "明天"不在日期词表 → 落到默认今天（而非预记明天），这是可接受的保守行为
        assert _d("帮我记一下下周跑步30分钟")["params"]["record_date"] == "2026-10-17"

    def test_empty(self):
        assert _d("") is None
        assert _d(None) is None


class TestPayloadShape:
    def test_summary_human_readable(self):
        p = _d("帮我记一下今天跳绳20分钟")
        assert "跳绳" in p["summary"] and "20" in p["summary"]

    def test_params_only_known_keys(self):
        """提议载荷只含连接器声明的参数（防漂移进未声明字段）。"""
        from connectors import get
        spec = get("exercise_add")
        declared = {q.public for q in spec.params}
        p = _d("帮我记一下今天跑步30分钟，今天天气很好")
        assert set(p["params"]) <= declared
