#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""跨来源并列展示（docs/179）：两张图各带各的证据，中间写清不可比较。

刻意**不做**的事
----------------
- 不画一张把两边柱子放一起的对比图（那会暗示可比）
- 不算差值、均值、最高值，不做补值
- 不写「哪个来源更准」

产出
----
1. `usda-chart-evidence.json` —— USDA 侧固定证据包（符合后端契约）
2. `cross-source-assessment.json` —— 逐层对照表（身份/概念/单位/基准/方法/统计对象/用途）
3. `side-by-side.html` —— 并列展示页，两张图各自内联 + 各自图注 + 对照表
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from pathlib import Path
from typing import Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_article_citation import canonical_digest, sha256_file  # noqa: E402

TFDA_CHART_ID = "chart-tfda-fiber-veg-6"
USDA_CHART_ID = "chart-usda-fiber-foundation-5"
TFDA_VERSION = "1.0.0"
USDA_VERSION = "1.0.0"


def b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def build_usda_evidence(chart_dir: Path) -> Dict:
    """按后端契约构造 USDA 侧证据包；文案只陈述已检查到的事实。"""
    verification = json.loads((chart_dir / "row-verification.json").read_text(encoding="utf-8"))
    chart_input = json.loads((chart_dir / "chart-input.json").read_text(encoding="utf-8"))
    records = []
    for r in sorted(verification["records"], key=lambda x: x["foodId"]):
        records.append({
            "foodId": r["foodId"],
            "name": r["name"],
            "lineNumber": None,
            "locator": r["locator"],
            "valuePer100g": r["valuePer100g"],
            "unit": r["unit"],
            "sampleCount": None,
            "standardDeviation": None,
            "derivationCode": r["derivationCode"],
            "derivationDescription": r["derivationDescription"],
            "isDerived": r["isDerived"],
            "sampleState": "未声明（状态词仅在 description 文本里）",
            "preparation": "未声明",
            "descriptionRaw": r["name"],
            "methodStatus": r["methodStatus"],
        })

    payload = {
        "evidenceVersion": USDA_VERSION,
        "chartId": USDA_CHART_ID,
        "chart": {
            "html": {"file": "chart.html", "sha256": sha256_file(chart_dir / "chart.html")},
            "png": {"file": "chart.png", "sha256": sha256_file(chart_dir / "chart.png")},
        },
        "source": {
            "datasetId": "us-usda-fdc",
            "datasetLabel": "USDA FoodData Central · Foundation Foods",
            "file": verification["sourceFile"],
            "sha256": verification["fileSha256"],
            "bytes": verification["fileBytes"],
            "versionNote": "來源入口未標明發布版次；以檔案內容摘要定版",
            "stagingDb": verification["stagingDb"],
        },
        "selection": {
            "category": None,
            "dataCategory": "Foundation",
            "analyte": "Fiber, total dietary",
            "basisColumn": "foodNutrient.amount",
            "minSampleCount": None,
            "recordsVerified": len(records),
            "recordsExcluded": len(verification["excluded"]),
            "note": "取本批 staging 中全部 5 条 total dietary fiber 观察，不做数值筛选",
        },
        "chartInputDigest": canonical_digest(chart_input),
        "records": records,
        "unknowns": {
            "method": {
                "status": "unverified",
                "statement": "測定方法未核：USDA 提供成分級候選方法，但無法綁定到具體觀察",
                "mustNotClaim": "不推斷這 5 條使用了相同測定方法，也不冒充電測值",
            },
            "standardDeviation": {
                "status": "not_provided",
                "statement": "來源未提供標準差，本圖不繪誤差棒",
                "mustNotClaim": "不補 0、不拿 data_points 冒充標準差",
            },
            "edibleBasis": {
                "status": "unclear",
                "statement": "「每 100 克」是否按可食部計，來源未明示；refuse 另表本批未導入",
            },
            "derivation": {
                "status": "partially_understood",
                "statement": "fdcId 746764 的總纖維 derivation=AS（Summed，分項相加），不是獨立實測值",
            },
            "samplingYear": {"status": "unclear", "statement": "本批記錄中無取樣年份"},
        },
        "caption": {
            "line1": "本圖無誤差棒：來源未提供標準差，不能補 0，也不能拿 data_points 冒充。",
            "line2": "橙色柱為派生值：fdcId 746764 的總膳食纖維 derivation=AS（Summed），不是獨立實測值。",
            "line3": "基準：foodNutrient.amount per 100 g。測定方法未核，本圖展示來源所報數值。",
            "line4": "「每 100 克」是否按可食部計，來源未明示；refuse 另表本批未導入。",
            "line5": "排序按 fdcId 固定，不是營養高低排名。",
            "line6": "與 TFDA 圖表不可比較：不同來源、不同食物身份、統計對象與方法口徑未對齊。",
        },
        "wordingGuard": {
            "allowed": ["并列展示两张独立来源图表"],
            "forbidden": ["USDA 比 TFDA 更準", "取兩來源平均", "纖維最高", "最健康"],
            "why": "跨來源身份、方法、可食部口徑均未對齊，不能做定量比較或合併補值",
        },
        "verificationScope": "5 條與原始記錄及選樣條件一致；不代表醫學審核，也不代表全部口徑已核",
    }
    payload["evidenceDigest"] = canonical_digest(
        {k: v for k, v in payload.items() if k != "evidenceDigest"})
    return payload


def build_assessment(tfda_ev: Dict, usda_ev: Dict, tfda_png: Path, usda_png: Path) -> Dict:
    """逐层给结论；每层写清依据，不共用一个「通过」。"""
    tfda_names = [r["name"] for r in tfda_ev["records"]]
    usda_names = [r["name"] for r in usda_ev["records"]]
    return {
        "schemaVersion": "cross-source-side-by-side/v1",
        "purpose": "並列證據，不是定量比較；結論是障礙清單，不是營養高低圖",
        "twoIndependentBlockers": [
            "食物身份沒有建立對應（名稱層零交集；唯一近似對還差保存/加工狀態）",
            "方法證據不足（TFDA 無方法列；USDA 成分級候選無法綁定到具體觀察）",
        ],
        "layers": [
            {
                "layer": "食物身份",
                "verdict": "未建立對應",
                "evidence": {
                    "tfda": tfda_names,
                    "usda": usda_names,
                    "nameOverlap": 0,
                    "nearestPair": ["胡蘿蔔（生、去皮）", "Carrots, frozen, unprepared"],
                    "whyNotSame": "同為胡蘿蔔/胡蘿蔔，但一側為生鮮單條樣品、另一側為冷凍未製備；"
                                  "保存與加工狀態不同，且無別名/學名/部位證據支援對應",
                },
            },
            {
                "layer": "成分概念",
                "verdict": "相關但不同",
                "evidence": {
                    "both": "總膳食纖維",
                    "usdaDerived": "fdcId 746764 為 derivation=AS（可溶 1.4 + 不溶 1.9 = 3.2），"
                                   "是分項求和的派生值，不是獨立實測",
                    "tfda": "全部為樣品基本資料的單條觀察，無 derivation 概念",
                },
            },
            {
                "layer": "单位",
                "verdict": "相同體系（可直接讀，不需換算）",
                "evidence": {"tfda": "g / 每100克含量", "usda": "g / foodNutrient.amount per 100 g"},
            },
            {
                "layer": "计量基准",
                "verdict": "未對齊",
                "evidence": {
                    "declared": "兩側都標每 100 克",
                    "tfda": "「每100克」是否按可食部計來源未明示；前處理描述僅為暗示",
                    "usda": "refuse（廢棄率）另表，本批未導入；可食部口徑未聲明",
                    "whyNotAligned": "數值都是每100克，但「100克是什麼」沒有對上",
                },
            },
            {
                "layer": "方法与来源",
                "verdict": "兩側都未綁定到具體觀察（原因不同）",
                "evidence": {
                    "tfda": "17 欄位無方法列；樣本數是樣本數量、標準差是離散程度指標",
                    "usda": "lab_method 按成分掛（成分級候選）；foodNutrient.derivation_id 按值掛"
                            "但只表推導方式；與 JSON 的值級綁定尚未建立",
                    "versions": {"tfda": tfda_ev["source"]["sha256"][:16],
                                 "usda": usda_ev["source"]["sha256"][:16]},
                },
            },
            {
                "layer": "统计对象",
                "verdict": "相關但不同",
                "evidence": {
                    "tfda": "樣品基本資料：單條樣品觀察，n 為樣本數量",
                    "usda": "Foundation 食物記錄（含 1 條 AS 派生值）；"
                            "data_points / median 含義與綁定關係未核",
                },
            },
            {
                "layer": "用途",
                "verdict": "逐项判定",
                "usage": {
                    "standaloneRecordDisplay": True,
                    "sideBySideEvidence": True,
                    "sameFoodReconciliation": False,
                    "quantitativeComparison": False,
                    "imputation": False,
                    "nutritionRanking": False,
                },
                "reason": "並列展示各自來源所報數值是允許的；"
                          "任何需要「同一食物」或「同一口徑」前提的用途都不成立",
            },
        ],
        "artifacts": {
            "tfda": {"chartId": TFDA_CHART_ID, "evidenceDigest": tfda_ev["evidenceDigest"],
                     "pngSha256": sha256_file(tfda_png), "records": len(tfda_ev["records"])},
            "usda": {"chartId": USDA_CHART_ID, "evidenceDigest": usda_ev["evidenceDigest"],
                     "pngSha256": sha256_file(usda_png), "records": len(usda_ev["records"])},
        },
    }


def esc(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def render_side_by_side(tfda_ev: Dict, usda_ev: Dict,
                        tfda_png: Path, usda_png: Path, assessment: Dict) -> str:
    def block(title: str, ev: Dict, png: Path, side: str) -> str:
        lines = "".join(f"<li>{esc(v)}</li>" for _, v in sorted(ev["caption"].items()))
        unknown_labels = {
            "method": "測定方法", "edibleBasis": "可食部口徑",
            "samplingYear": "採樣年份", "standardDeviation": "標準差",
            "derivation": "推導方式",
        }
        unknowns = "".join(
            f"<dt>{esc(unknown_labels.get(k, k))} · {esc(v.get('status',''))}</dt>"
            f"<dd>{esc(v.get('statement',''))}</dd>"
            for k, v in ev["unknowns"].items())
        return f"""
  <section class="card side-{side}">
    <h2>{esc(title)}</h2>
    <p class="meta">chartId <code>{esc(ev['chartId'])}</code> · 版本 {esc(ev['evidenceVersion'])}
       · 摘要 <code>{esc(ev['evidenceDigest'][:16])}…</code></p>
    <p class="meta">來源 {esc(ev['source']['datasetLabel'])} ·
       檔案 <code>{esc(ev['source']['file'])}</code> ·
       摘要 <code>{esc(ev['source']['sha256'][:16])}…</code></p>
    <img src="data:image/png;base64,{b64(png)}" alt="{esc(title)}">
    <ol class="cap">{lines}</ol>
    <dl class="unk">{unknowns}</dl>
    <p class="meta">記錄 {len(ev['records'])} 條 · 基準
       <code>{esc(ev['selection']['basisColumn'])}</code> · 分析項
       <code>{esc(ev['selection']['analyte'])}</code></p>
  </section>"""

    layer_rows = "".join(
        f"<tr><td>{esc(l['layer'])}</td><td class='v'>{esc(l['verdict'])}</td>"
        f"<td>{esc(json.dumps(l['evidence'], ensure_ascii=False)[:260])}</td></tr>"
        for l in assessment["layers"] if l["layer"] != "用途")
    usage = next(l for l in assessment["layers"] if l["layer"] == "用途")["usage"]
    usage_rows = "".join(
        f"<tr><td>{esc(k)}</td><td class='{'ok' if v else 'no'}'>"
        f"{'允許' if v else '不允許'}</td></tr>" for k, v in usage.items())

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>跨來源並列展示 · 膳食纖維（不可定量比較）</title>
<style>
  :root {{ color-scheme: light; }}
  body {{ margin:0; padding:26px 28px 44px; background:#f5f7f6; color:#1f2d29;
         font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans SC",sans-serif; }}
  .wrap {{ max-width:1180px; margin:0 auto; }}
  h1 {{ font-size:19px; margin:0 0 10px; }}
  .banner {{ background:#fff2ee; border:1px solid #e9bdb0; color:#8a3b22;
             border-radius:8px; padding:14px 18px; margin:0 0 20px; line-height:1.8; font-size:13px; }}
  .banner b {{ font-size:14px; }}
  .grid {{ display:grid; grid-template-columns:1fr 1fr; gap:18px; }}
  .card {{ background:#fff; border:1px solid #e2e8e4; border-radius:10px; padding:16px 18px; }}
  .card h2 {{ font-size:15px; margin:0 0 6px; }}
  .card img {{ display:block; width:100%; height:auto; border:1px solid #eef2f0; border-radius:6px; }}
  .meta {{ font-size:11px; color:#6b7a76; margin:4px 0; line-height:1.6; word-break:break-all; }}
  .cap {{ font-size:11.5px; color:#3d4a45; line-height:1.7; padding-left:18px; margin:12px 0 0; }}
  .unk {{ font-size:11px; margin:12px 0 0; }}
  .unk dt {{ font-weight:600; margin-top:6px; }}
  .unk dd {{ margin:2px 0 0; color:#5c6b65; }}
  table {{ width:100%; border-collapse:collapse; font-size:12px; margin-top:10px; }}
  th, td {{ border:1px solid #e6ecea; padding:7px 9px; text-align:left; vertical-align:top; }}
  th {{ background:#f4f7f6; font-size:11px; }}
  td.v {{ white-space:nowrap; font-weight:600; }}
  .ok {{ color:#2f6f5e; }} .no {{ color:#a03b22; }}
  .full {{ margin-top:20px; }}
  code {{ font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:10.5px; }}
  @media (max-width:900px) {{ .grid {{ grid-template-columns:1fr; }} }}
</style></head>
<body><div class="wrap">
  <h1>跨來源並列展示 · 膳食纖維（TFDA / USDA）</h1>
  <div class="banner">
    <b>這兩張圖不可定量比較。</b><br>
    左側是 TFDA「樣品基本資料」的 6 條單條樣品觀察，右側是 USDA Foundation 的 5 條食物記錄
    （其中 1 條為 AS 分項求和的派生值）。<br>
    兩側<b>不是同一食物</b>（名稱層零交集，唯一近似對還差冷凍/生鮮狀態），
    可食部口徑、方法綁定與統計對象均未對齊。<br>
    本頁只做<b>獨立來源記錄並列</b>：不取平均、不取最高、不取差值、
    不合併補值、不給營養高低結論，也不推斷哪一來源更準。
  </div>

  <div class="grid">
    {block('TFDA · 樣品基本資料（6 條）', tfda_ev, tfda_png, 'left')}
    {block('USDA · Foundation Foods（5 條）', usda_ev, usda_png, 'right')}
  </div>

  <section class="card full">
    <h2>逐層對照（先並列證據，再決定能否比較）</h2>
    <table>
      <thead><tr><th>層次</th><th>判定</th><th>依據</th></tr></thead>
      <tbody>{layer_rows}</tbody>
    </table>
    <h2 style="margin-top:18px">用途判定（不共用一個「通過」）</h2>
    <table><thead><tr><th>用途</th><th>是否允許</th></tr></thead>
      <tbody>{usage_rows}</tbody></table>
  </section>
</div></body></html>"""


def main() -> int:
    ap = argparse.ArgumentParser(description="生成跨来源并列展示与逐层对照")
    ap.add_argument("--tfda-evidence", default="test_results/s4-article-citation/chart-evidence.json")
    ap.add_argument("--tfda-png", default="test_results/s3-minimal-dataset/chart.png")
    ap.add_argument("--usda-dir", default="test_results/s9-usda-fiber")
    ap.add_argument("--out", default="test_results/s9-cross-source")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    usda_dir = Path(args.usda_dir)
    tfda_png, usda_png = Path(args.tfda_png), usda_dir / "chart.png"

    tfda_ev = json.loads(Path(args.tfda_evidence).read_text(encoding="utf-8"))
    usda_ev = build_usda_evidence(usda_dir)
    (out / "usda-chart-evidence.json").write_text(
        json.dumps(usda_ev, ensure_ascii=False, indent=2), encoding="utf-8")

    assessment = build_assessment(tfda_ev, usda_ev, tfda_png, usda_png)
    (out / "cross-source-assessment.json").write_text(
        json.dumps(assessment, ensure_ascii=False, indent=2), encoding="utf-8")

    html = render_side_by_side(tfda_ev, usda_ev, tfda_png, usda_png, assessment)
    (out / "side-by-side.html").write_text(html, encoding="utf-8")

    print("USDA 证据包:", usda_ev["chartId"], usda_ev["evidenceDigest"][:16] + "…")
    print("TFDA 证据包:", tfda_ev["chartId"], tfda_ev["evidenceDigest"][:16] + "…")
    print("逐层对照:", len(assessment["layers"]), "层")
    print("已写入 usda-chart-evidence.json / cross-source-assessment.json / side-by-side.html")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
