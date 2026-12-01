#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""文章引用链路：图表证据包 + 文章引用 + 渲染/导出（docs/173）。

要解决的四件事
--------------
1. **图表有固定证据包** —— chartId、图表文件摘要、来源文件摘要、6 条原始行定位、
   绘图输入摘要、生熟与前处理、每100克基准，以及方法与可食部口径的**未核状态**
2. **文章引用固定版本** —— 文章保存 `chartId + evidenceDigest`；
   证据包变了，旧文章仍引用原版本，**不静默替换**
3. **图注随图展示** —— 来源/原始样品为生/前处理差异/每100克基准/方法未核/
   可食部口径未明确/误差棒含义；完整行号与摘要收进"查看来源"
4. **证据缺失时不裸图** —— 明确提示"证据不可用"

用法
----
    python ai_service/scripts/build_article_citation.py build      # 建证据包 + 文章副本
    python ai_service/scripts/build_article_citation.py render     # 渲染预览与导出
    python ai_service/scripts/build_article_citation.py verify     # 三种状态自检
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional

sys_path_root = Path(__file__).resolve().parent.parent
import sys
if str(sys_path_root) not in sys.path:
    sys.path.insert(0, str(sys_path_root))

from services.chart_spec import extra_caption_lines, load_spec  # noqa: E402

DEFAULT_SPEC = "chart-tfda-fiber-veg-6"
SOURCE_ARTICLE_ID = 93

# 由 --spec 在 main() 里覆盖；默认值 = 图表一，保证旧命令行为不变
CHART_ID = "chart-tfda-fiber-veg-6"
EVIDENCE_VERSION = "1.0.0"
WORDING_GUARD: Dict = {}
ENGLISH_NAME_NOTES: Dict = {}
TEXTS: Dict = {}
SELECTION: Dict = {}
SOURCE_META: Dict = {}


def apply_spec(spec: Dict) -> None:
    """把规格里的可变部分装进模块常量。

    **规则不从这里来**：核对项、图注必含内容、不排名、不补值仍写死在代码里。
    """
    global CHART_ID, EVIDENCE_VERSION, WORDING_GUARD, ENGLISH_NAME_NOTES, TEXTS
    global SELECTION, SOURCE_META
    CHART_ID = spec["chartId"]
    EVIDENCE_VERSION = spec.get("evidenceVersion", "1.0.0")
    WORDING_GUARD = spec.get("wordingGuard") or {}
    ENGLISH_NAME_NOTES = spec.get("englishNameNotes") or {}
    TEXTS = spec.get("texts") or {}
    SELECTION = spec["selection"]
    SOURCE_META = {
        "datasetId": spec["datasetId"],
        "datasetLabel": spec.get("datasetLabel", ""),
        "file": Path(spec["sourceFile"]).name,
        "versionNote": spec.get("datasetVersionNote", ""),
    }


# 模块被直接 import 时（测试、其它脚本）也要有规格上下文，否则 SELECTION 为空。
# 默认装图表一的规格，与改动前写死常量的行为一致。
apply_spec(load_spec(DEFAULT_SPEC))

# 措辞边界：能说什么、不能说什么
WORDING_GUARD = {
    "allowed": [
        "这6条来源记录中，牛蒡所报数值最大",
        "6条与原始记录及选样条件一致",
    ],
    "forbidden": [
        "牛蒡纤维最高",
        "最健康",
        "膳食纤维含量排名第一",
    ],
    "why": ("核对通过只表示与原始记录及选样条件一致，"
            "不代表医学审核或全部口径已核；"
            "6 条样本不足以支撑'最高/最健康'这类结论"),
}

# 英文名备注：宽泛别名仅供召回，不可直接匹配
ENGLISH_NAME_NOTES = {
    "E2100201": {"englishRaw": "Garlic", "flag": "broad_alias",
                 "note": "青蒜（蒜苗）与蒜头不是同一形态，此英文名过宽，仅供召回，不可直接匹配"},
}


def _t(key: str):
    """取规格里的文本模板并填入占位符。

    占位符只有三个：{analyte} {count} {minSampleCount} ——
    它们是**这条记录的事实**，不是措辞自由度。
    """
    raw = TEXTS.get(key)
    if raw is None:
        raise KeyError(f"图表规格缺少 texts.{key}")
    values = {
        "analyte": SELECTION.get("analyte", ""),
        "count": len(_RECORDS_CACHE) or SELECTION.get("expectedCount", 0),
        "minSampleCount": SELECTION.get("minSampleCount", ""),
    }
    if isinstance(raw, list):
        return [item.format(**values) for item in raw]
    return raw.format(**values)


# 记录数在 build_chart_evidence 里才知道；文本渲染时用它填 {count}
_RECORDS_CACHE: List[Dict] = []


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_digest(payload) -> str:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 证据包

def build_chart_evidence(chart_dir: Path) -> Dict:
    """从已核对的产物生成图表证据包。"""
    verification = json.loads((chart_dir / "row-verification.json").read_text(encoding="utf-8"))
    chart_input = json.loads((chart_dir / "chart-input.json").read_text(encoding="utf-8"))

    records = []
    for rec in sorted(verification["records"], key=lambda r: r["foodId"]):
        desc = rec["description"]
        state = "生" if "樣品狀態:生" in desc else "未声明"
        prep = ""
        if "前處理描述:" in desc:
            prep = desc.split("前處理描述:", 1)[1].strip()
        records.append({
            "foodId": rec["foodId"],
            "name": rec["name"],
            "lineNumber": rec["lineNumber"],
            "locator": rec["locator"],
            "valuePer100g": rec["valuePer100g"],
            "unit": rec["unit"],
            "sampleCount": rec["sampleCount"],
            "standardDeviation": rec["standardDeviation"],
            "sampleState": state,
            "preparation": prep,
            "descriptionRaw": desc,
            "wasteRate": rec.get("wasteRate"),
            "englishNameNote": ENGLISH_NAME_NOTES.get(rec["foodId"]),
        })

    _RECORDS_CACHE.clear()
    _RECORDS_CACHE.extend(records)

    payload = {
        "evidenceVersion": EVIDENCE_VERSION,
        "chartId": CHART_ID,
        "chart": {
            "html": {"file": "chart.html",
                     "sha256": sha256_file(chart_dir / "chart.html")},
            "png": {"file": "chart.png",
                    "sha256": sha256_file(chart_dir / "chart.png")},
        },
        "source": {
            "datasetId": SOURCE_META["datasetId"],
            "datasetLabel": SOURCE_META["datasetLabel"],
            "file": SOURCE_META["file"],
            "sha256": verification["fileSha256"],
            "bytes": verification["fileBytes"],
            "versionNote": SOURCE_META["versionNote"],
        },
        "selection": {
            "category": SELECTION["category"],
            "dataCategory": SELECTION["dataCategory"],
            "analyte": SELECTION["analyte"],
            "basisColumn": SELECTION["basisColumn"],
            "minSampleCount": SELECTION["minSampleCount"],
            "recordsVerified": len(records),
            "recordsExcluded": len(verification["excluded"]),
        },
        "chartInputDigest": canonical_digest(chart_input),
        "records": records,
        "unknowns": {
            "method": {"status": "unverified",
                       "statement": _t("methodStatement"),
                       "mustNotClaim": _t("methodNotClaim")},
            "edibleBasis": {"status": "unclear",
                            "statement": _t("edibleBasisStatement"),
                            "evidence": _t("edibleBasisEvidence")},
            "samplingYear": {"status": "unclear",
                             "statement": _t("samplingYear")},
            "standardDeviation": {
                "status": "partially_understood",
                "confirmed": _t("sdConfirmed"),
                "notConfirmed": _t("sdNotConfirmed"),
                "caption": _t("captionLine1").rstrip("。"),
            },
        },
        "caption": _build_caption(records),
        "wordingGuard": WORDING_GUARD,
        "verificationScope": _t("verificationScope"),
    }
    payload["evidenceDigest"] = canonical_digest(payload)
    return payload


# ---------------------------------------------------------------- 文章副本

def _build_caption(records: List[Dict]) -> Dict:
    """图注：规格里的固定行 + 共享的动态规则行。

    动态行（统计对象差异 / SD=0 / 离散度过大）由 chart_spec.extra_caption_lines
    统一生成，图内 HTML 与证据包调用同一个函数 —— 避免 docs/177 那种
    同一句话在两处写法不同的欠债再次发生。
    """
    # 规格里叫 captionLineN，证据包里叫 lineN（对外契约不变）
    caption = {key.replace("captionLine", "line"): _t(key)
               for key in sorted(TEXTS) if key.startswith("captionLine")}
    for line in extra_caption_lines(SELECTION, records):
        caption[f"line{len(caption) + 1}"] = line
    return caption


def load_article(db_path: Path, article_id: int) -> Dict:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM article WHERE id=?", (article_id,)).fetchone()
    conn.close()
    if not row:
        raise SystemExit(f"文章 {article_id} 不存在")
    return dict(row)


def build_article_copy(article: Dict, evidence: Dict) -> Dict:
    """复制候选稿并插入图表引用（固定 evidenceDigest）。"""
    body = article["content"]
    # 插到"三、食物来源清单"之后 —— 图表与食物来源最相关
    anchor = "四、通用行动清单"
    insert = (
        "\n\n## 图表：6 条蔬菜来源记录的膳食纤维数值\n\n"
        f"{{{{CHART:{CHART_ID}}}}}\n\n"
        "这张图只展示 6 条来源记录的原始数值，用于说明「同一营养素在不同蔬菜上的差异有多大」。"
        "在这 6 条来源记录中，牛蒡所报数值最大（5.1 g/100 g）；"
        "但由于样本量仅 3–5、标准差最大 1.4 g，本文不据此给出「哪种蔬菜更值得吃」的结论。\n\n"
    )
    if anchor in body:
        body = body.replace(anchor, insert + anchor, 1)
    else:
        body = body + insert

    return {
        "copyOfArticleId": article["id"],
        "copyOfRevision": article.get("content_revision") or 1,
        "isCopy": True,
        "notPublished": True,
        "title": article["title"] + "（含图表引用·副本）",
        "topic": article["topic"],
        "category": article["category"],
        "body": body,
        "sources": json.loads(article["sources_json"] or "[]"),
        "chartRefs": [{
            "chartId": CHART_ID,
            "evidenceDigest": evidence["evidenceDigest"],
            "evidenceVersion": evidence["evidenceVersion"],
            "citedAt": "2026-11-02",
            "note": "文章固定引用此版本；证据包变化不静默替换",
        }],
    }


# ---------------------------------------------------------------- 渲染

def _chart_block(evidence: Optional[Dict], ref: Dict, mode: str,
                 chart_dir: Path, issue: str = "") -> str:
    """渲染图表块。证据缺失/变更时明确提示，不裸图。"""
    if evidence is None:
        return f"""
<figure class="chart-block chart-missing" data-chart-id="{ref['chartId']}">
  <div class="chart-missing-inner">
    <strong>证据不可用</strong>
    <p>找不到图表 <code>{ref['chartId']}</code> 的证据包，本文不展示裸图。</p>
    <p class="muted">文章引用版本：<code>{ref['evidenceDigest'][:16]}…</code></p>
  </div>
</figure>"""

    digest_note = ""
    if evidence["evidenceDigest"] != ref["evidenceDigest"]:
        digest_note = f"""
  <div class="chart-drift">
    <strong>证据包已变更，本文仍引用原版本。</strong>
    <p>引用版本 <code>{ref['evidenceDigest'][:16]}…</code>；
       当前证据 <code>{evidence['evidenceDigest'][:16]}…</code>。
       系统不会静默替换，需人工确认后再更新引用。</p>
  </div>"""

    if mode == "export":
        png_b64 = base64.b64encode((chart_dir / "chart.png").read_bytes()).decode("ascii")
        img = f'<img src="data:image/png;base64,{png_b64}" alt="膳食纖維每100克含量（6條來源記錄）">'
    else:
        img = '<img src="chart.png" alt="膳食纖維每100克含量（6條來源記錄）">'

    rows = "".join(
        f"<tr><td>{r['foodId']}</td><td>{r['name']}</td>"
        f"<td class='num'>{r['valuePer100g']:g}</td>"
        f"<td class='num'>{r['sampleCount']}</td>"
        f"<td class='num'>{r['standardDeviation']:g}</td>"
        f"<td>{r['sampleState']}</td><td class='prep'>{r['preparation'] or '—'}</td>"
        f"<td class='loc'>第 {r['lineNumber']} 行</td></tr>"
        for r in evidence["records"])

    cap = evidence["caption"]
    return f"""
<figure class="chart-block" data-chart-id="{ref['chartId']}">
  <div class="chart-frame">{img}</div>
  <p class="chart-scroll-hint">← 左右滑动可查看完整图表</p>
  <figcaption>
    <p>{cap['line1']}</p>
    <p>{cap['line2']}</p>
    <p>{cap['line3']}</p>
    <p>{cap['line4']}</p>
    <p>{cap['line5']}</p>
    <p class="src">來源：{evidence['source']['datasetLabel']}。
       {evidence['source']['versionNote']}。
       內容版本摘要 <code>{evidence['source']['sha256'][:16]}…</code></p>
  </figcaption>
  <details class="chart-sources">
    <summary>查看來源（6 條原始行定位與摘要）</summary>
    <table>
      <thead><tr><th>整合編號</th><th>名稱</th><th>g/100g</th><th>n</th><th>SD</th>
        <th>樣品狀態</th><th>前處理</th><th>定位</th></tr></thead>
      <tbody>{rows}</tbody>
    </table>
    <p class="muted">證據版本 {evidence['evidenceVersion']}；證據摘要
      <code>{evidence['evidenceDigest'][:24]}…</code>；
      圖表檔案摘要 <code>{evidence['chart']['png']['sha256'][:16]}…</code></p>
    <p class="muted">口徑未核：{evidence['unknowns']['edibleBasis']['statement']}；
      抽樣年份未載。</p>
  </details>
  {digest_note}
</figure>"""


def render_article(article_copy: Dict, evidence: Optional[Dict], mode: str,
                   chart_dir: Path) -> str:
    body_html = []
    for block in article_copy["body"].split("\n\n"):
        text = block.strip()
        if not text:
            continue
        if text.startswith("{{CHART:"):
            chart_id = text[len("{{CHART:"):-2].strip("{}")
            ref = next((r for r in article_copy["chartRefs"] if r["chartId"] == chart_id),
                       {"chartId": chart_id, "evidenceDigest": ""})
            body_html.append(_chart_block(evidence, ref, mode, chart_dir))
        elif text.startswith("## "):
            body_html.append(f"<h2>{text[3:]}</h2>")
        elif text.startswith("一、") or text.startswith("二、") or text.startswith("三、") \
                or text.startswith("四、"):
            body_html.append(f"<h2>{text}</h2>")
        else:
            body_html.append(f"<p>{text.replace(chr(10), '<br>')}</p>")

    sources = "".join(f"<li>{s}</li>" for s in article_copy["sources"])
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{article_copy['title']}</title>
<style>
  :root {{ color-scheme: light; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; padding:32px 20px 60px; background:#f6f8f7; color:#1f2d29;
         font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans SC",sans-serif;
         line-height:1.85; }}
  article {{ max-width:760px; margin:0 auto; background:#fff; border:1px solid #e2e8e4;
            border-radius:12px; padding:34px 40px 40px; }}
  h1 {{ font-size:22px; margin:0 0 6px; font-weight:700; line-height:1.4; }}
  .meta {{ font-size:12px; color:#8a9a95; margin:0 0 22px; }}
  .draft-badge {{ display:inline-block; font-size:11px; padding:2px 8px; border-radius:4px;
                 background:#fff4e5; color:#a35b2a; margin-right:8px; }}
  h2 {{ font-size:16px; margin:26px 0 10px; font-weight:650; }}
  p {{ margin:0 0 12px; font-size:15px; }}
  .chart-block {{ margin:26px 0; padding:0; }}
  .chart-frame {{ border:1px solid #e2e8e4; border-radius:10px; padding:10px;
                 background:#fff; overflow:hidden; }}
  .chart-frame img {{ display:block; width:100%; height:auto; max-width:100%; }}
  .chart-scroll-hint {{ display:none; font-size:11px; color:#8a9a95; margin:6px 2px 0; }}
  figcaption {{ margin-top:10px; font-size:12px; color:#5a6b66; line-height:1.7; }}
  figcaption p {{ margin:0 0 3px; font-size:12px; }}
  figcaption .src {{ color:#8a9a95; }}
  .chart-sources {{ margin-top:10px; font-size:12px; }}
  .chart-sources summary {{ cursor:pointer; color:#3f6359; }}
  .chart-sources table {{ width:100%; border-collapse:collapse; margin-top:8px; font-size:11px; }}
  .chart-sources th, .chart-sources td {{ padding:5px 6px; border-bottom:1px solid #eef2f0;
                                        text-align:left; vertical-align:top; }}
  .chart-sources th {{ background:#fafcfb; color:#6b7a76; font-weight:600; }}
  .chart-sources td.num {{ text-align:right; font-variant-numeric:tabular-nums; }}
  .chart-sources td.prep {{ color:#4a5a55; }}
  .chart-sources td.loc {{ color:#9aa8a3; white-space:nowrap; }}
  .muted {{ color:#8a9a95; }}
  .chart-drift {{ margin-top:10px; padding:10px 12px; border-radius:8px;
                 background:#fff4e5; border:1px solid #f0d9bd; font-size:12px; }}
  .chart-drift p {{ margin:4px 0 0; font-size:12px; }}
  .chart-missing {{ border:1px dashed #d9a4a4; border-radius:10px; background:#fdf4f4; }}
  .chart-missing-inner {{ padding:22px; text-align:center; }}
  .chart-missing-inner strong {{ color:#a33; font-size:14px; }}
  .chart-missing-inner p {{ margin:6px 0 0; font-size:12px; color:#7a5a5a; }}
  code {{ font-size:11px; background:#f1f5f3; padding:1px 5px; border-radius:3px; }}
  .refs {{ margin-top:28px; padding-top:16px; border-top:1px solid #eef2f0;
          font-size:12px; color:#6b7a76; }}
  .refs ol {{ margin:6px 0 0; padding-left:20px; }}
  @media (max-width: 640px) {{
    body {{ padding:16px 10px 40px; }}
    article {{ padding:20px 16px 26px; border-radius:8px; }}
    h1 {{ font-size:18px; }}
    p {{ font-size:14px; }}
    /* 手机上不把整图缩到看不清：保底宽度 + 容器内横向滑动 */
    .chart-frame {{ padding:4px; overflow-x:auto; -webkit-overflow-scrolling:touch; }}
    .chart-frame img {{ min-width:560px; }}
    .chart-scroll-hint {{ display:block; }}
    .chart-sources table {{ font-size:10px; }}
    .chart-sources td.prep, .chart-sources th:nth-child(6),
    .chart-sources td:nth-child(6) {{ display:none; }}
  }}
</style></head>
<body>
<article>
  <h1>{article_copy['title']}</h1>
  <p class="meta">
    <span class="draft-badge">候选稿副本 · 未发布</span>
    来源文章 #{article_copy['copyOfArticleId']} 修订 {article_copy['copyOfRevision']} ·
    分类 {article_copy['category']}
  </p>
  {''.join(body_html)}
  <div class="refs"><strong>参考来源</strong><ol>{sources}</ol></div>
</article>
</body></html>"""


# ---------------------------------------------------------------- 主流程

def cmd_build(args) -> int:
    chart_dir = Path(args.chart_dir)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    evidence = build_chart_evidence(chart_dir)
    (out / "chart-evidence.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")

    article = load_article(Path(args.db), SOURCE_ARTICLE_ID)
    copy = build_article_copy(article, evidence)
    (out / "article-copy.json").write_text(
        json.dumps(copy, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"图表证据包：{evidence['chartId']}  digest={evidence['evidenceDigest'][:16]}…")
    print(f"  记录 {len(evidence['records'])} 条 | 图表 png {evidence['chart']['png']['sha256'][:12]}…")
    print(f"  来源 {evidence['source']['file']} sha256={evidence['source']['sha256'][:16]}…")
    print(f"文章副本：{copy['title']}（引用 digest={copy['chartRefs'][0]['evidenceDigest'][:16]}…）")
    return 0


def stage_chart_assets(chart_dir: Path, out: Path, evidence: Optional[Dict]) -> Optional[str]:
    """把图表文件复制到文章目录，让预览页的相对引用能真的加载。

    上一版直接引用 `chart.png`，但它在另一个目录 —— 预览页图片 404，
    手机端只剩 alt 文字。**这类"渲染时丢失"正是要验的东西。**
    复制后按证据包里的摘要复核一次，不一致就报错。
    """
    if not evidence:
        return None
    src = chart_dir / "chart.png"
    dst = out / "chart.png"
    if not src.exists():
        raise SystemExit(f"图表文件不存在：{src}")
    dst.write_bytes(src.read_bytes())
    actual = sha256_file(dst)
    expected = evidence["chart"]["png"]["sha256"]
    if actual != expected:
        raise SystemExit(f"复制后摘要不一致：{actual[:16]}… != {expected[:16]}…")
    return actual


def cmd_render(args) -> int:
    out = Path(args.out)
    chart_dir = Path(args.chart_dir)
    copy = json.loads((out / "article-copy.json").read_text(encoding="utf-8"))
    ev_path = out / "chart-evidence.json"
    evidence = json.loads(ev_path.read_text(encoding="utf-8")) if ev_path.exists() else None

    staged = stage_chart_assets(chart_dir, out, evidence)

    preview = render_article(copy, evidence, "preview", chart_dir)
    (out / "article-preview.html").write_text(preview, encoding="utf-8")

    export = render_article(copy, evidence, "export", chart_dir)
    (out / "article-export.html").write_text(export, encoding="utf-8")

    # 两种异常页，用于验收（不是给人看的正文）
    missing = render_article(copy, None, "preview", chart_dir)
    (out / "article-missing.html").write_text(missing, encoding="utf-8")

    if evidence:
        drifted = json.loads(json.dumps(evidence))
        drifted["evidenceDigest"] = "0" * 64
        (out / "article-drift.html").write_text(
            render_article(copy, drifted, "preview", chart_dir), encoding="utf-8")

    if staged:
        print(f"已复制 chart.png 到文章目录，摘要复核一致（{staged[:12]}…）")
    print(f"已渲染 article-preview.html（{'证据就绪' if evidence else '证据缺失'}）")
    print(f"已导出 article-export.html（图表已内联，{len(export)//1024} KB）")
    print("已生成 article-missing.html / article-drift.html（验收用）")
    return 0


def cmd_verify(args) -> int:
    """三种状态自检：正常 / 证据变更 / 证据缺失。"""
    out = Path(args.out)
    chart_dir = Path(args.chart_dir)
    copy = json.loads((out / "article-copy.json").read_text(encoding="utf-8"))
    evidence = json.loads((out / "chart-evidence.json").read_text(encoding="utf-8"))

    checks: List[Dict] = []

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "pass": bool(ok), "detail": detail})

    # 正常
    html = render_article(copy, evidence, "preview", chart_dir)
    check("图表已嵌入", "<img src=\"chart.png\"" in html, "preview 引用 chart.png")
    check("图注含误差棒说明", evidence["caption"]["line1"] in html, "line1")
    check("图注含原始样品为生", "原始樣品狀態：生" in html, "line2")
    check("图注含方法未核", "測定方法未核" in html, "line3")
    check("图注含可食部未明示", "是否按可食部計，來源未明示" in html, "line4")
    check("图注含非排名声明", "不是營養高低排名" in html, "line5")
    check("查看来源含行号", "第 116528 行" in html, "locator")
    check("查看来源含摘要", evidence["evidenceDigest"][:24] in html, "digest")

    # 证据变更：不静默替换
    drifted = json.loads(json.dumps(evidence))
    drifted["evidenceDigest"] = "0" * 64
    html_drift = render_article(copy, drifted, "preview", chart_dir)
    check("证据变更时有提示", "证据包已变更" in html_drift, "drift banner")
    check("证据变更时不静默替换",
          copy["chartRefs"][0]["evidenceDigest"][:16] in html_drift, "保留引用版本")

    # 证据缺失：不裸图
    html_missing = render_article(copy, None, "preview", chart_dir)
    check("证据缺失时提示不可用", "证据不可用" in html_missing, "missing block")
    check("证据缺失时不渲染图表", "chart.png" not in html_missing, "无裸图")

    # 导出：图内联
    export = render_article(copy, evidence, "export", chart_dir)
    check("导出内联图表", "data:image/png;base64," in export, "base64 inline")
    check("导出不依赖外部图", 'src="chart.png"' not in export, "no external ref")

    # 措辞边界
    for phrase in WORDING_GUARD["forbidden"]:
        check(f"未出现禁用措辞「{phrase}」", phrase not in html, "wording guard")

    for c in checks:
        print(f"  {'✓' if c['pass'] else '✗'} {c['check']} — {c['detail']}")
    failed = [c for c in checks if not c["pass"]]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} 通过")
    (out / "citation-verify.json").write_text(
        json.dumps({"checks": checks, "allPass": not failed}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    return 0 if not failed else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="文章引用链路")
    parser.add_argument("command", choices=["build", "render", "verify"])
    parser.add_argument("--db", default="backend-health/data/health.db")
    parser.add_argument("--chart-dir", default="test_results/s3-minimal-dataset")
    parser.add_argument("--out", default="test_results/s4-article-citation")
    parser.add_argument("--spec", default=DEFAULT_SPEC,
                        help="图表规格 chartId 或 JSON 路径")
    args = parser.parse_args()
    apply_spec(load_spec(args.spec))
    return {"build": cmd_build, "render": cmd_render, "verify": cmd_verify}[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
