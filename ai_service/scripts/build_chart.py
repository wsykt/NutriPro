#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""配置驱动的图表构建器（docs/176）。

与 docs/172 的 build_minimal_chart.py 的关系
-------------------------------------------
那个脚本把"膳食纖維 / 蔬菜類 / 6 个整合編號 / 轴到 7.5"全写死在代码里。
换成钙就得改代码，那不叫复用。

这里只保留**规则**写死在代码里（核对项、图注必含内容、不排名、不补值、
任何一条不过就排除而不是找替代项），把**可变部分**（分析项、单位、食物清单、
轴范围、标题、措辞边界）交给 JSON 规格。

    python ai_service/scripts/build_chart.py --spec chart-tfda-calcium-veg-6

输出与 docs/172 完全一致的四件套：
    row-verification.json / chart-input.csv / chart-input.json / chart.html
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from html import escape as html_escape
import sys
from pathlib import Path
from typing import Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.chart_spec import (REQUIRED_CHECKS, extra_caption_lines,
                                 load_spec, resolve_axis)  # noqa: E402

SD_CAPTION = "誤差棒表示來源提供的標準差，不是信賴區間；樣本數按來源紀錄展示"
METHOD_NOTE = "測定方法未核，本圖展示來源所報數值"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_number(text: str):
    """原值常带前导空格；解析失败返回 None（不猜）。"""
    stripped = (text or "").strip()
    if not stripped:
        return None
    try:
        return float(stripped)
    except ValueError:
        return None


def load_rows(csv_path: Path, spec: Dict) -> Dict[str, Dict]:
    """按整合編號 + 分析项定位，保留 1-based 数据行号。"""
    selection = spec["selection"]
    wanted = set(selection["foodIds"])
    found: Dict[str, Dict] = {}
    with open(csv_path, encoding="utf-8-sig", newline="") as handle:
        for lineno, row in enumerate(csv.DictReader(handle), start=2):
            if row["整合編號"] in wanted and row["分析項"] == selection["analyte"]:
                found[row["整合編號"]] = {**row, "_line": lineno}
    return found


def verify(csv_path: Path, spec: Dict) -> Dict:
    """逐条核对。返回 {records, excluded, fileInfo}。

    任何一条不通过 → 进 excluded 并写原因，**不找替代项凑数**。
    """
    selection = spec["selection"]
    analyte = selection["analyte"]
    unit = selection["expectedUnit"]
    min_n = selection["minSampleCount"]
    basis = selection["basisColumn"]

    rows = load_rows(csv_path, spec)
    digest = sha256_file(csv_path)

    records: List[Dict] = []
    excluded: List[Dict] = []

    for food_id in selection["foodIds"]:
        row = rows.get(food_id)
        if row is None:
            excluded.append({"foodId": food_id,
                             "reason": f"原文件中找不到该整合編號 + {analyte} 的行"})
            continue

        # 名称排除规则终于真正生效（docs/178）：之前规格里写了这一项，
        # 构建器却不读它 —— "看起来排除了，其实没有"。
        # 注意它与**记录粒度绑定**：樣品平均值记录的名称都带「平均值」，
        # 所以换记录粒度时排除词表必须跟着换，不能照搬。
        patterns = selection.get("excludeNamePatterns") or []
        hit = [w for w in patterns if w and w in (row["樣品名稱"] or "")]
        if hit:
            excluded.append({"foodId": food_id, "name": row["樣品名稱"],
                             "reason": "名称命中排除词：" + "、".join(hit)})
            continue

        value = parse_number(row[basis])
        samples = parse_number(row["樣本數"])
        sd = parse_number(row["標準差"])
        checks = []

        def check(name: str, ok: bool, detail: str) -> None:
            checks.append({"check": name, "pass": bool(ok), "detail": detail})

        desc = (row["內容物描述"] or "").strip()

        check(REQUIRED_CHECKS[0], row["整合編號"] == food_id, row["整合編號"])
        check(REQUIRED_CHECKS[1], row["分析項"] == analyte, f"{row['分析項']}（{row['分析項分類']}）")
        check(REQUIRED_CHECKS[2], row["食品分類"] == selection["category"], row["食品分類"])
        check(REQUIRED_CHECKS[3], row["資料類別"] == selection["dataCategory"], row["資料類別"])
        check(REQUIRED_CHECKS[4], value is not None, row[basis].strip())
        check(REQUIRED_CHECKS[5], row["含量單位"].strip() == unit, row["含量單位"])
        check(REQUIRED_CHECKS[6], basis in row, basis)
        check(REQUIRED_CHECKS[7], samples is not None and samples >= min_n, row["樣本數"])
        check(REQUIRED_CHECKS[8], sd is not None, row["標準差"])
        # 状态是否声明 —— 不由筛选规则补出来
        check(REQUIRED_CHECKS[9], "樣品狀態" in desc, desc or "（空）")
        check(REQUIRED_CHECKS[10], "前處理描述" in desc, desc or "（空）")

        if not all(c["pass"] for c in checks):
            failed = [c["check"] for c in checks if not c["pass"]]
            excluded.append({"foodId": food_id, "name": row["樣品名稱"],
                             "reason": "未通过核对：" + "、".join(failed)})
            continue

        records.append({
            "foodId": food_id,
            "name": row["樣品名稱"],
            "nameEn": row["樣品英文名稱"],
            "alias": row["俗名"],
            "category": row["食品分類"],
            "dataCategory": row["資料類別"],
            "analyte": row["分析項"],
            "analyteGroup": row["分析項分類"],
            "valuePer100g": value,
            "unit": row["含量單位"].strip(),
            "basisColumn": basis,
            "sampleCount": int(samples),
            "standardDeviation": sd,
            "wasteRate": (row["廢棄率"] or "").strip() or None,
            "description": desc,
            "contentVersionDigest": digest,
            "locator": (f"{csv_path.name} 第 {row['_line']} 行"
                        f"（整合編號={food_id}，分析項={analyte}）"),
            "lineNumber": row["_line"],
            "checks": checks,
        })

    return {
        "chartId": spec["chartId"],
        "sourceFile": csv_path.name,
        "sourcePath": str(csv_path),
        "fileSha256": digest,
        "fileBytes": csv_path.stat().st_size,
        "records": records,
        "excluded": excluded,
    }


def build_chart_input(verified: Dict) -> List[Dict]:
    """绘图输入：只保留画图需要的字段，按整合編號固定排序（不是数值排序）。"""
    rows = []
    for rec in sorted(verified["records"], key=lambda r: r["foodId"]):
        rows.append({
            "foodId": rec["foodId"],
            "name": rec["name"],
            "valuePer100g": rec["valuePer100g"],
            "unit": rec["unit"],
            "sampleCount": rec["sampleCount"],
            "standardDeviation": rec["standardDeviation"],
            "lower": round(rec["valuePer100g"] - rec["standardDeviation"], 2),
            "upper": round(rec["valuePer100g"] + rec["standardDeviation"], 2),
            "description": rec["description"],
            "locator": rec["locator"],
        })
    return rows


def write_chart_input(rows: List[Dict], out_dir: Path) -> None:
    with open(out_dir / "chart-input.csv", "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    (out_dir / "chart-input.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


def render_html(rows: List[Dict], verified: Dict, spec: Dict) -> str:
    """自包含 HTML 图表：柱状图 + 均值±1SD 误差棒 + 附表。"""
    titles = spec["titles"]
    unit = spec["selection"]["expectedUnit"]
    axis = resolve_axis(spec, rows)

    width, height = 860, 420
    pad_left, pad_right, pad_top, pad_bottom = 70, 30, 30, 92
    plot_w = width - pad_left - pad_right
    plot_h = height - pad_top - pad_bottom
    y_max = axis["max"]
    n = len(rows)

    # 误差棒超出轴顶就报错，**不静默裁切** —— 裁掉的那截正是离散度最大的部分
    over = [r for r in rows if r["upper"] > y_max + 1e-9]
    if over:
        raise ValueError(
            "误差棒上界超出轴范围：" +
            "、".join(f"{r['name']} {r['upper']:g} > {y_max:g}" for r in over) +
            "；请在规格里调大 axis.max，或留空走自动计算")

    slot = plot_w / n
    bar_w = min(64, slot * 0.5)

    def y_of(value: float) -> float:
        return pad_top + plot_h * (1 - value / y_max)

    parts = [
        f'<svg viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="{titles["ariaLabel"]}" style="width:100%;height:auto;font-family:'
        f'-apple-system,BlinkMacSystemFont,Segoe UI,Noto Sans SC,sans-serif">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
    ]

    for tick in axis["ticks"]:
        y = y_of(tick)
        parts.append(f'<line x1="{pad_left}" y1="{y:.1f}" x2="{width - pad_right}" '
                     f'y2="{y:.1f}" stroke="#e8ecea" stroke-width="1"/>')
        parts.append(f'<text x="{pad_left - 10}" y="{y + 4:.1f}" text-anchor="end" '
                     f'font-size="11" fill="#6b7a76">{tick:g}</text>')
    parts.append(f'<text x="{pad_left - 10}" y="{pad_top - 12}" text-anchor="end" '
                 f'font-size="11" fill="#6b7a76">{unit}/100g</text>')

    for index, row in enumerate(rows):
        cx = pad_left + slot * (index + 0.5)
        x = cx - bar_w / 2
        y_val = y_of(row["valuePer100g"])
        y_lo = y_of(max(row["lower"], 0.0))   # 负下界没有意义，压到 0
        y_hi = y_of(row["upper"])

        parts.append(f'<rect x="{x:.1f}" y="{y_val:.1f}" width="{bar_w:.1f}" '
                     f'height="{pad_top + plot_h - y_val:.1f}" fill="#4a7c6f" rx="3"/>')
        parts.append(f'<line x1="{cx:.1f}" y1="{y_hi:.1f}" x2="{cx:.1f}" y2="{y_lo:.1f}" '
                     f'stroke="#2f4f47" stroke-width="1.5"/>')
        for yy in (y_hi, y_lo):
            parts.append(f'<line x1="{cx - 9:.1f}" y1="{yy:.1f}" x2="{cx + 9:.1f}" '
                         f'y2="{yy:.1f}" stroke="#2f4f47" stroke-width="1.5"/>')
        # 数值放在**误差棒上端之上**，避免被竖线穿过
        parts.append(f'<text x="{cx:.1f}" y="{y_hi - 8:.1f}" text-anchor="middle" '
                     f'font-size="12" font-weight="600" fill="#1f2d29">'
                     f'{row["valuePer100g"]:g}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{pad_top + plot_h + 18:.1f}" '
                     f'text-anchor="middle" font-size="10" fill="#6b7a76">'
                     f'n={row["sampleCount"]} SD={row["standardDeviation"]:g}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{pad_top + plot_h + 36:.1f}" '
                     f'text-anchor="middle" font-size="12" fill="#1f2d29">{row["name"]}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{pad_top + plot_h + 52:.1f}" '
                     f'text-anchor="middle" font-size="10" fill="#9aa8a3">'
                     f'{row["foodId"]}</text>')

    parts.append(f'<line x1="{pad_left}" y1="{pad_top + plot_h}" '
                 f'x2="{width - pad_right}" y2="{pad_top + plot_h}" '
                 f'stroke="#c9d4d0" stroke-width="1"/>')
    parts.append("</svg>")
    svg = "".join(parts)

    table_rows = "".join(
        f"<tr><td>{r['foodId']}</td><td>{r['name']}</td>"
        f"<td class='num'>{r['valuePer100g']:g}</td>"
        f"<td class='num'>{r['sampleCount']}</td>"
        f"<td class='num'>{r['standardDeviation']:g}</td>"
        f"<td class='desc'>{r['description']}</td>"
        f"<td class='loc'>{r['locator']}</td></tr>"
        for r in rows)

    digest = verified["fileSha256"]
    min_n = spec["selection"]["minSampleCount"]
    # 动态图注行与证据包共用同一个生成函数；无触发时为空字符串，
    # 图表一/钙图的 HTML 因此逐字节不变
    extra_html = "".join("<br>" + html_escape(line)
                         for line in extra_caption_lines(spec["selection"], rows))
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>{titles["htmlTitle"]}</title>
<style>
  :root {{ color-scheme: light; }}
  body {{ margin:0; padding:28px 32px 40px; background:#f6f8f7; color:#1f2d29;
         font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans SC",sans-serif; }}
  .card {{ max-width:960px; margin:0 auto 20px; background:#fff; border:1px solid #e2e8e4;
          border-radius:10px; padding:20px 24px; }}
  h1 {{ font-size:17px; margin:0 0 4px; font-weight:650; }}
  .sub {{ font-size:12px; color:#6b7a76; margin:0 0 16px; }}
  table {{ width:100%; border-collapse:collapse; font-size:12px; }}
  th, td {{ padding:6px 8px; border-bottom:1px solid #eef2f0; text-align:left;
           vertical-align:top; }}
  th {{ font-size:11px; color:#6b7a76; font-weight:600; background:#fafcfb; }}
  td.num {{ text-align:right; font-variant-numeric:tabular-nums; }}
  td.desc {{ color:#4a5a55; font-size:11px; }}
  td.loc {{ color:#9aa8a3; font-size:11px; }}
  .note {{ font-size:11.5px; line-height:1.75; color:#4a5a55; margin:10px 0 0; }}
  .note b {{ color:#a35b2a; font-weight:600; }}
  .tag {{ display:inline-block; font-size:11px; padding:1px 7px; border-radius:3px;
         background:#eef4f1; color:#3f6359; margin-right:6px; }}
</style></head>
<body>
<div class="card">
  <h1>{titles["heading"]}</h1>
  <p class="sub">
    <span class="tag">單一來源</span><span class="tag">單一營養素</span>
    <span class="tag">{spec["selection"]["category"]} · {spec["selection"]["dataCategory"]}</span>
    <span class="tag">n ≥ {min_n}</span>
  </p>
  {svg}
</div>

<div class="card">
  <table>
    <thead><tr>
      <th>整合編號</th><th>名稱</th><th>{titles["tableHeader"]}</th><th>n</th><th>SD</th>
      <th>內容物描述（原文）</th><th>來源定位</th>
    </tr></thead>
    <tbody>{table_rows}</tbody>
  </table>
  <p class="note">
    <b>圖注</b>：{SD_CAPTION}。<br>
    資料集：{spec["datasetLabel"]}。{spec.get("chartVersionNote") or spec.get("datasetVersionNote", "")}。<br>
    內容版本摘要（SHA256）：<code>{digest}</code>。<br>
    基準：{spec["selection"]["basisColumn"]}（每 100 克），非每單位含量。<br>
    {METHOD_NOTE} —— <b>不推斷這 {n} 條使用了相同測定方法</b>。<br>
    n ≥ {min_n} 是本批<b>選樣條件</b>，不代表資料品質已通過。<br>
    排序按整合編號固定，<b>不是營養高低排名</b>。{extra_html}
  </p>
</div>
</body></html>"""


def build(spec: Dict, csv_path: Path, out_dir: Path) -> Dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    verified = verify(csv_path, spec)
    (out_dir / "row-verification.json").write_text(
        json.dumps(verified, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[{spec['chartId']}] 文件 SHA256: {verified['fileSha256'][:16]}…")
    print(f"  核对通过 {len(verified['records'])} 条，排除 {len(verified['excluded'])} 条")
    for rec in verified["records"]:
        print(f"    ✓ L{rec['lineNumber']:<7} {rec['foodId']} {rec['name'][:8]:<10} "
              f"{rec['valuePer100g']:>5}{rec['unit']} n={rec['sampleCount']} "
              f"SD={rec['standardDeviation']}")
    for item in verified["excluded"]:
        print(f"    ✗ {item['foodId']} {item.get('name', '')} — {item['reason']}")

    if not verified["records"]:
        print("[FATAL] 没有通过核对的记录，不出图")
        return {"ok": False, "reason": "no_records"}

    rows = build_chart_input(verified)
    write_chart_input(rows, out_dir)
    html = render_html(rows, verified, spec)
    (out_dir / "chart.html").write_text(html, encoding="utf-8")

    axis = resolve_axis(spec, rows)
    print(f"  轴范围 {axis['max']:g}（{axis['source']}）")
    print(f"  已写入 row-verification.json / chart-input.csv / chart-input.json / chart.html")
    return {"ok": True, "records": len(rows), "excluded": len(verified["excluded"]),
            "axis": axis, "fileSha256": verified["fileSha256"]}


def main() -> int:
    parser = argparse.ArgumentParser(description="按图表规格构建图表")
    parser.add_argument("--spec", required=True,
                        help="chartId（在 ai_service/config/charts/ 下）或规格 JSON 路径")
    parser.add_argument("--csv", default=None, help="覆盖规格里的来源文件")
    parser.add_argument("--out", default=None, help="覆盖规格里的输出目录")
    args = parser.parse_args()

    spec = load_spec(args.spec)
    csv_path = Path(args.csv or spec["sourceFile"])
    out_dir = Path(args.out or spec["outDir"])

    result = build(spec, csv_path, out_dir)
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
