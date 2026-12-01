#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""图表规格：把"哪一批记录、画哪个营养素"变成配置，而不是每次改代码（docs/176）。

为什么要有这个
--------------
第一张图（docs/172）的选样条件、轴范围、标题、措辞边界全写死在脚本里。
换成钙就得改代码 —— 那不叫复用，只是再手工做一遍。

这里把可变部分抽成 JSON：来源文件、分析项、单位、样本数下限、食物清单、
轴范围、标题、措辞边界。**不变的部分仍然写死在代码里**（核对项、图注必含内容、
不排名、不补值），因为那些是规则，不该由配置放松。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Dict, List, Optional

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config" / "charts"

# 规则性内容：不放进配置，避免"改配置就能放松规则"
REQUIRED_CHECKS = (
    "整合編號一致",
    "分析项一致",
    "分类一致",
    "资料类别一致",
    "数值可解析",
    "单位符合预期",
    "基准列存在",
    "样本数达到下限",
    "标准差可解析",
    "內容物描述声明了样品状态",
    "內容物描述声明了前处理",
)


def spec_path(chart_id: str) -> Path:
    return CONFIG_DIR / f"{chart_id}.json"


def load_spec(chart_id_or_path: str) -> Dict:
    """按 chartId 或直接给路径加载规格。"""
    candidate = Path(chart_id_or_path)
    path = candidate if candidate.suffix == ".json" else spec_path(chart_id_or_path)
    if not path.exists():
        raise FileNotFoundError(f"找不到图表规格：{path}")
    spec = json.loads(path.read_text(encoding="utf-8"))

    for key in ("chartId", "datasetId", "sourceFile", "outDir", "selection", "titles"):
        if key not in spec:
            raise ValueError(f"图表规格缺少字段 {key}：{path}")
    for key in ("analyte", "basisColumn", "expectedUnit", "minSampleCount", "foodIds"):
        if key not in spec["selection"]:
            raise ValueError(f"图表规格 selection 缺少字段 {key}：{path}")
    if not spec["selection"]["foodIds"]:
        raise ValueError(f"图表规格 foodIds 为空：{path}")

    spec["_path"] = str(path)
    return spec


def nice_step(raw: float) -> float:
    """把任意步长收敛到 1/2/5 × 10^k，让刻度是人能读的数。"""
    if raw <= 0:
        return 1.0
    exponent = math.floor(math.log10(raw))
    base = 10 ** exponent
    for factor in (1, 2, 5, 10):
        if raw <= factor * base:
            return factor * base
    return 10 * base


def resolve_axis(spec: Dict, rows: List[Dict]) -> Dict:
    """轴范围：规格里给了就用，没给就按**误差棒上界**自动算。

    自动算而不是按均值：误差棒超出顶部的图会被裁掉，看起来像没有离散度。
    """
    axis = spec.get("axis") or {}
    if axis.get("max") and axis.get("ticks"):
        return {"max": float(axis["max"]), "ticks": list(axis["ticks"]), "source": "spec"}

    upper = max((r["upper"] for r in rows), default=1.0)
    # 目标 6 格：格子太少会让柱高难读，太多会挤
    step = nice_step(max(upper, 1.0) / 6.0)
    top = math.ceil(max(upper, 1.0) / step) * step
    ticks = []
    value = 0.0
    while value <= top + 1e-9:
        ticks.append(round(value, 6))
        value += step
    return {"max": top, "ticks": ticks, "source": "auto"}


def fmt_tick(value: float) -> str:
    return f"{value:g}"


# ---------------------------------------------------------------- 动态图注规则
#
# 这些是**规则不是配置**：只要数据满足条件就必须写进图注，改配置关不掉。
# 图内 HTML 与证据包 caption 都调用同一个函数，避免 docs/177 那种
# 「同一句话两处写法不同」再次发生。

STAT_OBJECT_NOTE = (
    "統計對象：本圖為「樣品平均值」（多條樣品彙總），"
    "與「樣品基本資料」的單條樣品記錄不同；"
    "兩者不可混比、不可直接相減或合併計算。"
    "此處 n 為參與彙總的樣品數，不是重複測定次數。"
)

SD_ZERO_NOTE = (
    "部分記錄的標準差為 0，誤差棒退化為一條橫線；這不表示沒有變異。"
)


def extra_caption_lines(selection: Dict, records: List[Dict]) -> List[str]:
    """按数据算出必须追加的图注行；没有触发时返回空列表。

    顺序固定，保证同一份数据在图内 HTML 与证据包里得到完全相同的行。
    """
    lines: List[str] = []

    # 1) 统计对象不同：平均值 vs 单条样品
    if selection.get("dataCategory") == "樣品平均值":
        lines.append(STAT_OBJECT_NOTE)

    # 2) 标准差为 0：误差棒退化，不能读成"无变异"
    if any(r.get("standardDeviation") == 0 for r in records):
        lines.append(SD_ZERO_NOTE)

    # 3) 离散度过大：必须点名（文案与 docs/176 保持一致，不改已登记证据）
    unstable = []
    for rec in records:
        mean = rec.get("valuePer100g")
        sd = rec.get("standardDeviation")
        if mean and sd is not None and mean > 0 and sd / mean > 0.5:
            unstable.append(
                f"{rec['name']}（{rec['valuePer100g']:g}{rec['unit']} ± "
                f"{sd:g}，标准差约为均值的 {sd / mean * 100:.0f}%）")
    if unstable:
        lines.append("注意离散度：" + "、".join(unstable) +
                     " —— 该条不宜当作稳定值，也不宜据此判断食物间高低。")
    return lines
