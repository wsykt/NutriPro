# -*- coding: utf-8 -*-
"""路由前置归一化测试（07 §6 缺口修复）。

纪律：只补明确信号，验证"记录型"不会误触发为"请求型"。
"""
import pytest

from agent.normalize import normalize_for_routing


@pytest.mark.parametrize("text,expect_signal", [
    # 位移型活动带数字 → 运动（缺口#2 核心）
    ("前天跑了五公里，昨天歇了，今天想练练腿", "运动"),
    ("早上游泳两千米", "运动"),
    ("骑了二十公里自行车", "运动"),
    ("晚饭后散步半小时", "运动"),
    ("我每天快走四十分钟", "运动"),
    # 训练意图：练+部位 / 训练 / 健身
    ("今天想练练腿", "运动"),
    ("给我排一周的训练计划", "运动"),
    ("增肌期撸铁", "运动"),
    # 餐次 + 规划词 → 食谱
    ("帮我安排这周的午饭食谱", "食谱"),
    ("晚上订个低脂晚餐", "食谱"),
    ("午餐吃什么好", "食谱"),
])
def test_normalize_adds_signal(text, expect_signal):
    out = normalize_for_routing(text)
    assert expect_signal in out, f"{text!r} 应补 {expect_signal}，实际 {out!r}"


@pytest.mark.parametrize("text", [
    # 记录型：无数字、无规划词 → 不误触发
    "今天跑步了",                     # 日志，无数字
    "昨天练练字",                     # 练字非运动
    "午饭吃了红烧肉",                 # 记录，无规划词
    "早餐喝了一杯咖啡",               # 记录
    "今天好累啊",                     # 闲聊
    "高血压能吃咸菜吗",               # 问句，无规划词
    "周二换成蒸鱼",                   # 改单，无餐次/运动
])
def test_normalize_no_false_signal(text):
    out = normalize_for_routing(text)
    assert " 运动" not in out and " 食谱" not in out, (
        f"{text!r} 不应补信号，实际 {out!r}")


def test_normalize_empty():
    assert normalize_for_routing("") == ""
    assert normalize_for_routing(None) == ""


def test_dispatch_exercise_after_normalize():
    """端到端：归一化后"前天跑了五公里…"应路由到 exercise（缺口#2 修复）。"""
    from agent.dispatcher import dispatch
    r = dispatch("前天跑了五公里，昨天歇了，今天想练练腿",
                 allow_local=False)
    assert r.mode == "capability" and r.capability == "exercise", (
        f"应路由 exercise，实际 ({r.mode},{r.capability})")
