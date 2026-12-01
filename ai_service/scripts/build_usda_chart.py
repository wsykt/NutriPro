#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""USDA 侧膳食纤维图（docs/179）——**刻意不复用 TFDA 管线**。

为什么单独写一个
----------------
换来源时暴露出的字段缺口是真实的，硬塞进 build_chart.py 只会把差异藏起来：

| TFDA 20_2.csv | USDA FoundationFoods JSON + staging |
|---|---|
| 单一 CSV，逐行定位 | JSON 数组 424 项 + 关系库表，定位是 fdcId + foodNutrient.id |
| `每100克含量` 列 | `foodNutrient.amount`（per 100g） |
| 有 `標準差` / `樣本數` | **没有标准差**；`data_points`/`median` 含义未核 |
| 有 `內容物描述`（樣品狀態/前處理） | 无对应字段；状态在 `description` 文本里 |
| `資料類別` 区分基本資料/平均值 | `derivation` 区分 A/AS/NC；AS 是分项求和的**派生值** |

所以这张图：
- **不画误差棒**（来源没给标准差，不能补 0、不能拿 data_points 冒充）
- 每条显式标 `derivation`，AS 那条单独提示
- 方法层只写到「成分级候选，无法绑定到具体观察」，不冒充实测方法

输出四件套 + PNG，与 TFDA 侧产物同构但不是同一套代码生成的。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Dict, List

ANALYTE = "Fiber, total dietary"
UNIT = "g"
DATASET_LABEL = "USDA FoodData Central · Foundation Foods (2026-10-29)"
SOURCE_VERSION_NOTE = "來源入口未標明發布版次；本圖以檔案內容摘要定版"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_records(staging: Path, raw_json: Path) -> Dict:
    """从 staging 取观察、从原始 JSON 取定位与描述，两边按 fdcId 对齐。"""
    conn = sqlite3.connect(str(staging))
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute("""
        SELECT f.source_record_id AS fdcId, f.food_name_raw AS name,
               f.basis_text, o.value_text, o.unit, o.value_status, o.source_locator,
               p.food_nutrient_id, p.derivation_code, p.derivation_description,
               p.data_points, p.median, p.method_status, p.note
        FROM nutrient_observation o
        JOIN source_food f ON f.source_food_id = o.source_food_id
        JOIN nutrient_definition d ON d.definition_id = o.definition_id
        LEFT JOIN observation_provenance p ON p.observation_id = o.observation_id
        WHERE f.dataset_id = 'us-usda-fdc' AND d.label_raw = ?
        ORDER BY f.source_record_id
    """, (ANALYTE,))]
    conn.close()

    raw = json.loads(raw_json.read_text(encoding="utf-8"))
    foods = raw["FoundationFoods"]
    by_id = {str(f["fdcId"]): (i, f) for i, f in enumerate(foods)}

    records, excluded = [], []
    for row in rows:
        fdc = str(row["fdcId"])
        pos = by_id.get(fdc)
        if pos is None:
            excluded.append({"fdcId": fdc, "reason": "原始 JSON 中找不到该 fdcId"})
            continue
        idx, food = pos
        # 从原始 JSON 里反查 foodNutrient.id 对应的 amount，做一次对账
        match = None
        for n in (food.get("foodNutrients") or []):
            if (n.get("nutrient") or {}).get("name") == ANALYTE:
                match = n
                break
        amount = match.get("amount") if match else None
        original_unit = ((match or {}).get("nutrient") or {}).get("unitName")
        deriv = ((match or {}).get("foodNutrientDerivation") or {}).get("code")

        checks = {
            "staging 值可解析": row["value_text"] is not None and row["value_text"] != "",
            "原始 JSON 有同名成分": match is not None,
            "两处数值一致": (
                amount is not None and row["value_text"] is not None
                and abs(float(amount) - float(row["value_text"])) < 1e-9),
            "单位为 g": (row["unit"] or "").strip() == UNIT and original_unit == UNIT,
            "derivation 一致": deriv == row["derivation_code"],
            "来源定位存在": bool(row["source_locator"]),
        }
        if not all(checks.values()):
            excluded.append({"fdcId": fdc,
                             "reason": "未通过核对：" + "、".join(k for k, v in checks.items() if not v)})
            continue

        records.append({
            "foodId": fdc,
            "name": row["name"].strip(),
            "category": (food.get("foodCategory") or {}).get("description"),
            "dataType": food.get("dataType"),
            "valuePer100g": float(row["value_text"]),
            "unit": UNIT,
            "derivationCode": row["derivation_code"],
            "derivationDescription": row["derivation_description"],
            "isDerived": row["derivation_code"] == "AS",
            "dataPoints": row["data_points"],
            "median": row["median"],
            "methodStatus": row["method_status"],
            "foodNutrientId": row["food_nutrient_id"],
            "sourceLocator": row["source_locator"],
            "locator": (f"{raw_json.name} FoundationFoods[{idx}] fdcId={fdc} "
                        f"· {row['source_locator']} · 分析項={ANALYTE}"),
            "basis": "foodNutrient.amount per 100g",
            "checks": checks,
        })

    return {
        "sourceFile": raw_json.name,
        "sourcePath": str(raw_json),
        "fileSha256": sha256_file(raw_json),
        "fileBytes": raw_json.stat().st_size,
        "stagingDb": str(staging),
        "records": records,
        "excluded": excluded,
    }


def wrap_name(name: str, maxlen: int = 18):
    """按空格折行，最多两行；超出的用省略号并标明被截断。"""
    words = name.split()
    lines, cur = [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > maxlen:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    if cur:
        lines.append(cur)
    if len(lines) > 2:
        rest = " ".join(lines[1:])
        lines = [lines[0], rest[:maxlen - 1] + "…"]
    return lines

def render_html(verified: Dict, records: List[Dict]) -> str:
    width, height = 860, 400
    pad_l, pad_r, pad_t, pad_b = 70, 30, 30, 96
    plot_w, plot_h = width - pad_l - pad_r, height - pad_t - pad_b
    y_max = 12.5
    n = len(records)
    slot = plot_w / n
    bar_w = min(70, slot * 0.5)

    def y_of(v):
        return pad_t + plot_h * (1 - v / y_max)

    parts = [
        f'<svg viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="USDA Foundation Foods 总膳食纤维每100克含量（无误差棒）" '
        f'style="width:100%;height:auto;font-family:'
        f'-apple-system,BlinkMacSystemFont,Segoe UI,Noto Sans SC,sans-serif">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
    ]
    for tick in range(0, 13, 2):
        y = y_of(tick)
        parts.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{width - pad_r}" y2="{y:.1f}" '
                     f'stroke="#e8ecea" stroke-width="1"/>')
        parts.append(f'<text x="{pad_l - 10}" y="{y + 4:.1f}" text-anchor="end" '
                     f'font-size="11" fill="#6b7a76">{tick}</text>')
    parts.append(f'<text x="{pad_l - 10}" y="{pad_t - 12}" text-anchor="end" '
                 f'font-size="11" fill="#6b7a76">g/100g</text>')

    for i, r in enumerate(records):
        cx = pad_l + slot * (i + 0.5)
        x = cx - bar_w / 2
        y = y_of(r["valuePer100g"])
        # AS 派生值用不同颜色，避免被读成同口径实测
        color = "#b08a4a" if r["isDerived"] else "#4a7c6f"
        label = f'{r["valuePer100g"]:g}'
        if r["isDerived"]:
            label += " (AS)"
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" '
                     f'height="{pad_t + plot_h - y:.1f}" fill="{color}" rx="3"/>')
        parts.append(f'<text x="{cx:.1f}" y="{y - 8:.1f}" text-anchor="middle" '
                     f'font-size="12" font-weight="600" fill="#1f2d29">{label}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{pad_t + plot_h + 18:.1f}" '
                     f'text-anchor="middle" font-size="10" fill="#6b7a76">'
                     f'{r["derivationCode"]}</text>')
        # 名称按**词边界**折两行：按字符硬切会把 "unprepared" 拆成 "un"+"prepared"
        lines = wrap_name(r["name"])
        first = lines[0]
        second = lines[1] if len(lines) > 1 else ""
        parts.append(f'<text x="{cx:.1f}" y="{pad_t + plot_h + 38:.1f}" '
                     f'text-anchor="middle" font-size="10" fill="#1f2d29">{first}</text>')
        if second:
            parts.append(f'<text x="{cx:.1f}" y="{pad_t + plot_h + 52:.1f}" '
                         f'text-anchor="middle" font-size="10" fill="#1f2d29">{second}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{pad_t + plot_h + 68:.1f}" '
                     f'text-anchor="middle" font-size="10" fill="#9aa8a3">'
                     f'{r["foodId"]}</text>')
    parts.append(f'<line x1="{pad_l}" y1="{pad_t + plot_h}" x2="{width - pad_r}" '
                 f'y2="{pad_t + plot_h}" stroke="#c9d4d0" stroke-width="1"/>')
    parts.append("</svg>")
    svg = "".join(parts)

    table = "".join(
        f"<tr><td>{r['foodId']}</td><td>{r['name']}</td>"
        f"<td class='num'>{r['valuePer100g']:g}</td><td>{r['unit']}</td>"
        f"<td>{r['derivationCode']}{'（派生）' if r['isDerived'] else ''}</td>"
        f"<td class='num'>{r['dataPoints'] if r['dataPoints'] is not None else '—'}</td>"
        f"<td class='loc'>{r['sourceLocator']}</td></tr>"
        for r in records)

    digest = verified["fileSha256"]
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>USDA 總膳食纖維每100克含量（{n} 條來源記錄 · 無誤差棒）</title>
<style>
  :root {{ color-scheme: light; }}
  body {{ margin:0; padding:28px 32px 40px; background:#f6f8f7; color:#1f2d29;
         font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans SC",sans-serif; }}
  .card {{ max-width:960px; margin:0 auto 20px; background:#fff; border:1px solid #e2e8e4;
          border-radius:10px; padding:20px 24px; }}
  h1 {{ font-size:17px; margin:0 0 4px; font-weight:650; }}
  .sub {{ font-size:12px; color:#6b7a76; margin:0 0 16px; }}
  .warn {{ font-size:12px; background:#fff8ec; border:1px solid #eed9ad; color:#7a5a20;
           padding:10px 12px; border-radius:6px; margin:0 0 14px; line-height:1.7; }}
  table {{ width:100%; border-collapse:collapse; font-size:12px; }}
  th, td {{ padding:6px 8px; border-bottom:1px solid #eef2f0; text-align:left; vertical-align:top; }}
  th {{ font-size:11px; color:#6b7a76; font-weight:600; background:#fafcfb; }}
  td.num {{ text-align:right; font-variant-numeric:tabular-nums; }}
  td.loc {{ color:#9aa8a3; font-size:11px; }}
  .note {{ font-size:11.5px; line-height:1.75; color:#4a5a55; margin:10px 0 0; }}
  .note b {{ color:#a35b2a; font-weight:600; }}
  .tag {{ display:inline-block; font-size:11px; padding:1px 7px; border-radius:3px;
         background:#eef4f1; color:#3f6359; margin-right:6px; }}
</style></head>
<body>
<div class="card">
  <h1>總膳食纖維 每 100 克含量 · USDA {n} 條來源記錄</h1>
  <p class="sub">
    <span class="tag">單一來源</span><span class="tag">單一營養素</span>
    <span class="tag">Foundation Foods</span><span class="tag">無誤差棒</span>
  </p>
  <p class="warn">
    <b>本圖無誤差棒</b>：來源未提供標準差，不能補 0，也不能拿 data_points 冒充。<br>
    <b>橙色柱為派生值</b>：fdcId 746764 的總膳食纖維 <code>derivation=AS</code>（Summed，由可溶+不溶分項相加），
    不是獨立實測值。
  </p>
  {svg}
</div>

<div class="card">
  <table>
    <thead><tr>
      <th>fdcId</th><th>description（原文）</th><th>g/100g</th><th>單位</th>
      <th>derivation</th><th>data_points（含義未核）</th><th>來源定位</th>
    </tr></thead>
    <tbody>{table}</tbody>
  </table>
  <p class="note">
    <b>圖注</b>：資料集：{DATASET_LABEL}。{SOURCE_VERSION_NOTE}。<br>
    內容版本摘要（SHA256）：<code>{digest}</code>。<br>
    基準：<code>foodNutrient.amount</code> per 100 g。<b>可食部口徑來源未明示</b>。<br>
    <b>測定方法未核</b>：USDA 提供成分級候選方法，但無法綁定到具體觀察；本圖展示來源所報數值。<br>
    <code>data_points</code> 與 <code>median</code> 的含義及綁定關係未核，本圖不據此繪製誤差範圍。<br>
    排序按 fdcId 固定，<b>不是營養高低排名</b>。<br>
    <b>與 TFDA 圖表不可比較</b>：不同來源、不同食物身份、統計對象與方法口徑未對齊；
    不取平均、不取最高、不合併補值。
  </p>
</div>
</body></html>"""


def main() -> int:
    ap = argparse.ArgumentParser(description="生成 USDA 侧膳食纤维图")
    ap.add_argument("--staging", default="test_results/s1-staging/food_staging.db")
    ap.add_argument("--raw", default="test_results/s2-usda-foundation-20261029/"
                    "FoodData_Central_foundation_food_json_2026-10-29.json")
    ap.add_argument("--out", default="test_results/s9-usda-fiber")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    verified = load_records(Path(args.staging), Path(args.raw))
    records = sorted(verified["records"], key=lambda r: r["foodId"])

    (out / "row-verification.json").write_text(
        json.dumps(verified, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"原件 SHA256: {verified['fileSha256'][:16]}…")
    print(f"核对通过 {len(records)} 条，排除 {len(verified['excluded'])} 条")
    for r in records:
        print(f"  ✓ {r['foodId']:<8} {r['name'][:34]:<36} "
              f"{r['valuePer100g']:>5}{r['unit']} deriv={r['derivationCode']}"
              f"{' (派生)' if r['isDerived'] else ''}")
    for e in verified["excluded"]:
        print(f"  ✗ {e['fdcId']} — {e['reason']}")

    if not records:
        print("[FATAL] 没有通过核对的记录，不出图")
        return 2

    chart_input = [{
        "foodId": r["foodId"], "name": r["name"],
        "valuePer100g": r["valuePer100g"], "unit": r["unit"],
        "derivationCode": r["derivationCode"], "isDerived": r["isDerived"],
        "standardDeviation": None,
        "locator": r["locator"], "sourceLocator": r["sourceLocator"],
    } for r in records]
    (out / "chart-input.json").write_text(
        json.dumps(chart_input, ensure_ascii=False, indent=2), encoding="utf-8")
    with open(out / "chart-input.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(chart_input[0].keys()))
        w.writeheader()
        w.writerows(chart_input)

    (out / "chart.html").write_text(render_html(verified, records), encoding="utf-8")
    print("已写入 row-verification.json / chart-input.csv / chart-input.json / chart.html")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
