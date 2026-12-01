#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
生成文章里的数据图（SVG）

⚠️ 已退居备选（2026-10-23）：正文图表改为 ```chart 块，由前端
`renderMarkdown` 画内联 SVG（bar / donut / range 三种），改一个数就重画，
不必再生成静态资产。这份脚本保留只为一件事：**导出可独立分发的静态 SVG**
（比如给外部投稿、或页面不跑 JS 的场景）。
日常加图请直接写 chart 块，不要再用这里生成的文件——两套实现迟早画得不一样。

一套模板出三种图：区间条、横向柱状、环形占比。都按 640px 宽设计——
文章里 .fig-data 会铺满正文栏，矢量放大不糊，但画布不能按 1200 画再缩一半，
那样字号会被等比缩小到 8px，正文里根本看不清。

为什么不是照片：营养类文章里"多少克、差多少、占几成"这类结论，
照片只能表达"有这个东西"，图表才能表达"差 3 倍"。

用法：
  python scripts/make_figure_svg.py            # 全部生成
  python scripts/make_figure_svg.py protein-foods   # 只生成一张
"""
import math
import sys
from pathlib import Path

# 与展厅同一套配色（DemoShell 的 --paper / --amber / --ink / --muted）
PAPER = "#fbf7ef"
INK = "#211c15"
MUTED = "#7a7164"
FAINT = "#9a9081"
AMBER = "#a8651c"
AMBER_MID = "#c08442"
AMBER_LIGHT = "#dcb37e"
NEUTRAL = "#c9bfae"
LINE = "#e2dacd"

W, H = 640, 420
SANS = "'Microsoft YaHei','Noto Sans SC',sans-serif"
SERIF = "'Noto Serif SC','Songti SC',Georgia,serif"


def header(title: str, subtitle: str) -> str:
    return (
        f'<rect width="{W}" height="{H}" fill="{PAPER}"/>'
        f'<text x="34" y="44" font-family="{SERIF}" font-size="19" font-weight="600" fill="{INK}">{title}</text>'
        f'<text x="34" y="66" font-family="{SANS}" font-size="10.5" fill="{MUTED}">{subtitle}</text>'
    )


def footer(lines: list[str]) -> str:
    y = 372
    out = []
    for ln in lines:
        out.append(f'<text x="34" y="{y}" font-family="{SANS}" font-size="9.5" fill="{FAINT}">{ln}</text>')
        y += 18
    return "".join(out)


def svg(body: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">'
        f"{body}</svg>\n"
    )


def range_chart() -> str:
    """区间条：每日蛋白质推荐量（按体重）"""
    x0, x1, axis_y, max_g = 118, 608, 300, 210
    scale = (x1 - x0) / max_g
    grid = []
    for g in range(0, max_g + 1, 50):
        x = x0 + g * scale
        grid.append(
            f'<line x1="{x:.1f}" y1="96" x2="{x:.1f}" y2="{axis_y}" stroke="{LINE}" stroke-width="1"/>'
            f'<text x="{x:.1f}" y="{axis_y + 16}" font-size="9.5" fill="{FAINT}" text-anchor="middle">{g}</text>'
        )

    rows = []
    for i, kg in enumerate([60, 75, 90]):
        top = 108 + i * 66
        rows.append(f'<text x="{x0 - 14}" y="{top + 11}" font-size="11" fill="{INK}" text-anchor="end">{kg} kg</text>')
        for j, (lo, hi, color) in enumerate([(1.0, 1.2, NEUTRAL), (1.6, 2.2, AMBER)]):
            a, b = kg * lo, kg * hi
            x = x0 + a * scale
            w = (b - a) * scale
            y = top + j * 20
            rows.append(
                f'<rect x="{x:.1f}" y="{y:.0f}" width="{w:.1f}" height="14" rx="2.5" fill="{color}"/>'
                f'<text x="{x + w + 7:.1f}" y="{y + 11:.0f}" font-size="10.5" fill="{MUTED}">{a:.0f}–{b:.0f} g</text>'
            )

    legend = (
        f'<rect x="424" y="30" width="10" height="10" rx="2" fill="{NEUTRAL}"/>'
        f'<text x="440" y="39" font-family="{SANS}" font-size="9.5" fill="{MUTED}">普通成人 1.0–1.2 g/kg</text>'
        f'<rect x="424" y="48" width="10" height="10" rx="2" fill="{AMBER}"/>'
        f'<text x="440" y="57" font-family="{SANS}" font-size="9.5" fill="{MUTED}">增肌训练 1.6–2.2 g/kg</text>'
    )

    body = (
        header("每天该吃多少蛋白质", "同一套指南，两种目标：普通成人的推荐量与增肌训练者的目标区间")
        + legend + "".join(grid) + "".join(rows)
        + f'<line x1="{x0}" y1="{axis_y}" x2="{x1}" y2="{axis_y}" stroke="{MUTED}" stroke-width="1"/>'
        + f'<text x="{x1}" y="{axis_y + 32}" font-family="{SANS}" font-size="9.5" fill="{FAINT}" text-anchor="end">克 / 天（g/d）</text>'
        + footer([
            "数据：中国居民膳食指南（2022）；ISSN 蛋白质与运动营养立场声明（2017）",
            "注：按体重折算，未考虑肾功能异常等需要限制蛋白质的情况。",
        ])
    )
    return svg(body)


def bar_chart() -> str:
    """横向柱状：每 100 g 食物的蛋白质含量"""
    data = [
        ("黄豆（干）", 35.0),
        ("牛肉（瘦）", 20.2),
        ("鸡胸肉", 19.4),
        ("鸡蛋", 13.3),
        ("北豆腐", 12.2),
        ("全脂牛奶", 3.0),
    ]
    x0, x1, max_v = 128, 596, 40
    scale = (x1 - x0) / max_v
    grid = []
    for g in range(0, max_v + 1, 10):
        x = x0 + g * scale
        grid.append(f'<line x1="{x:.1f}" y1="96" x2="{x:.1f}" y2="292" stroke="{LINE}" stroke-width="1"/>')
        grid.append(f'<text x="{x:.1f}" y="308" font-size="9.5" fill="{FAINT}" text-anchor="middle">{g}</text>')

    rows = []
    for i, (name, v) in enumerate(data):
        y = 104 + i * 31
        w = v * scale
        color = AMBER if i < 3 else AMBER_LIGHT
        rows.append(
            f'<text x="{x0 - 12}" y="{y + 14}" font-size="10.5" fill="{INK}" text-anchor="end">{name}</text>'
            f'<rect x="{x0}" y="{y}" width="{w:.1f}" height="19" rx="2.5" fill="{color}"/>'
            f'<text x="{x0 + w + 7:.1f}" y="{y + 14}" font-size="10.5" fill="{MUTED}">{v:g} g</text>'
        )

    body = (
        header("同样 100 克，蛋白质差了 10 倍", "前三种是日常最容易吃够量的来源，牛奶垫底但胜在好入口")
        + "".join(grid) + "".join(rows)
        + f'<line x1="{x0}" y1="292" x2="{x1}" y2="292" stroke="{MUTED}" stroke-width="1"/>'
        + f'<text x="{x1}" y="330" font-family="{SANS}" font-size="9.5" fill="{FAINT}" text-anchor="end">每 100 g 可食部（g）</text>'
        + footer([
            "数据：中国食物成分表（第 6 版）；黄豆为干重，豆腐、牛奶为市售常见规格。",
            "注：含量高不等于该多吃——还要看一次能吃多少、以及氨基酸组成。",
        ])
    )
    return svg(body)


def donut_chart() -> str:
    """环形图：一日蛋白质来源示例"""
    parts = [
        ("肉禽鱼", 45, AMBER),
        ("蛋奶", 25, AMBER_MID),
        ("豆制品", 20, AMBER_LIGHT),
        ("蛋白粉", 10, NEUTRAL),
    ]
    cx, cy, r_out, r_in = 196, 232, 92, 58
    total = sum(p[1] for p in parts)
    angle = -90.0
    arcs = []
    for name, pct, color in parts:
        sweep = pct / total * 360
        a0 = math.radians(angle)
        a1 = math.radians(angle + sweep)
        large = 1 if sweep > 180 else 0
        x0, y0 = cx + r_out * math.cos(a0), cy + r_out * math.sin(a0)
        x1, y1 = cx + r_out * math.cos(a1), cy + r_out * math.sin(a1)
        x2, y2 = cx + r_in * math.cos(a1), cy + r_in * math.sin(a1)
        x3, y3 = cx + r_in * math.cos(a0), cy + r_in * math.sin(a0)
        arcs.append(
            f'<path d="M{x0:.1f},{y0:.1f} A{r_out},{r_out} 0 {large} 1 {x1:.1f},{y1:.1f} '
            f'L{x2:.1f},{y2:.1f} A{r_in},{r_in} 0 {large} 0 {x3:.1f},{y3:.1f} Z" fill="{color}"/>'
        )
        angle += sweep

    legend = []
    for i, (name, pct, color) in enumerate(parts):
        y = 150 + i * 40
        legend.append(f'<rect x="352" y="{y}" width="11" height="11" rx="2" fill="{color}"/>')
        legend.append(f'<text x="374" y="{y + 10}" font-family="{SANS}" font-size="11" fill="{INK}">{name}</text>')
        legend.append(f'<text x="600" y="{y + 10}" font-family="{SANS}" font-size="11" fill="{MUTED}" text-anchor="end">{pct}%</text>')

    center = (
        f'<text x="{cx}" y="{cy - 2}" text-anchor="middle" font-family="{SERIF}" font-size="26" font-weight="600" fill="{INK}">140 g</text>'
        f'<text x="{cx}" y="{cy + 18}" text-anchor="middle" font-family="{SANS}" font-size="10" fill="{MUTED}">70 kg · 每日总量</text>'
    )

    body = (
        header("一天的蛋白质从哪来", "总量够了还不够：来源单一会让某些必需氨基酸长期偏低")
        + "".join(arcs) + center + "".join(legend)
        + footer([
            "示例：70 kg 增肌期按 2.0 g/kg 计算，合计 140 g；比例可按饮食习惯调整。",
            "注：豆制品与谷物搭配能补齐限制性氨基酸，不必全靠动物蛋白。",
        ])
    )
    return svg(body)


CHARTS = {
    "protein-requirement": range_chart,
    "protein-foods": bar_chart,
    "protein-split": donut_chart,
}


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    out_dir = root / "frontend-health" / "public" / "demo" / "articles"
    out_dir.mkdir(parents=True, exist_ok=True)

    names = sys.argv[1:] or list(CHARTS)
    for name in names:
        builder = CHARTS.get(name)
        if not builder:
            print(f"unknown chart: {name} (available: {', '.join(CHARTS)})")
            continue
        path = out_dir / f"{name}.svg"
        path.write_text(builder(), encoding="utf-8")
        print(f"written {path.name} ({path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
