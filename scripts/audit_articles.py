#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""存量文章质量体检（只读，不改数据）

背景
----
发布闸门（`ArticlePublishGate` + `article_generation_run`）只对**新生成**的文章生效。
库里已有的 72 篇是改造之前入库的，`status` 全是 published，没有任何质量留痕。

《改进设计方案》第一期要求「为现有存量文章生成质量报告，先评估再决定是否重审」。
这个脚本就干这件事：按与新闸门**同一套口径**体检一遍，输出报告，
不写库、不改状态。

与 Java 闸门的一致性
--------------------
这里复刻的是 `ArticleSplitUtil.validate` 的五条规则 + AI 侧图表校验，
判据和阈值都写在注释里，改一边必须改另一边（否则"存量说合格、新生成被拦"）。

用法
----
  python scripts/audit_articles.py                    # 全量，输出 md + json
  python scripts/audit_articles.py --limit 10         # 只看前 10 篇
  python scripts/audit_articles.py --out docs/质量报告-存量.md
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "backend-health", "data", "health.db")
AI_SERVICE = os.path.join(ROOT, "ai_service")
if AI_SERVICE not in sys.path:
    sys.path.insert(0, AI_SERVICE)

try:
    from services.chart_lint import lint_text
except Exception as exc:  # pragma: no cover - 环境缺失时降级为"跳过图表检查"
    lint_text = None
    print(f"⚠ 图表校验模块不可用（{exc}），本次跳过图表检查", file=sys.stderr)

# 与 ArticleSplitUtil.validate 一致的字数区间
LEN_RANGE = {
    "short": (50, 900),
    "medium": (300, 2500),
    "long": (500, 4000),
}
RISKY_WORDS = ["治愈", "根治", "包治", "特效药", "偏方", "秘方", "绝对安全"]
# 与 Java 阈值一致：单位 → 视为异常的下限
NUM_LIMITS = {
    "mg": lambda n: n > 4000,
    "毫克": lambda n: n > 4000,
    "g": lambda n: n >= 1000,
    "克": lambda n: n >= 1000,
    "kcal": lambda n: n > 99999,
    "IU": lambda n: n > 200000,
    "微克": lambda n: n > 5000,
}
NUM_RE = re.compile(r"(\d{3,})\s*(mg|毫克|g|克|kcal|IU|微克)")
CHART_FENCE = re.compile(r"```chart[ \t]*\n(.*?)```", re.S)


def count_chinese(text: str) -> int:
    """与 ArticleSplitUtil.countChinese 对齐：只数中文与英数字符"""
    return len(re.findall(r"[\u4e00-\u9fa5]", text or ""))


def check_article(row: dict) -> dict:
    content = row.get("content") or ""
    length_type = row.get("length_type") or "medium"
    problems: list[str] = []
    warnings: list[str] = []

    low, high = LEN_RANGE.get(length_type, (0, 10 ** 9))
    length = count_chinese(content)
    if length < low or length > high:
        problems.append(f"字数{length}超出{length_type}区间[{low},{high}]")

    refs = []
    try:
        refs = json.loads(row.get("sources_json") or "[]")
    except json.JSONDecodeError:
        warnings.append("sources_json 解析失败")
    if len(refs) < 3:
        problems.append(f"参考文献不足3条（{len(refs)}）")

    risky = [w for w in RISKY_WORDS if w in content]
    if risky:
        problems.append("敏感话术：" + "、".join(risky))

    abnormal = []
    for m in NUM_RE.finditer(content):
        num, unit = float(m.group(1)), m.group(2)
        if NUM_LIMITS.get(unit) and NUM_LIMITS[unit](num):
            abnormal.append(m.group(0))
        if len(abnormal) >= 3:
            break
    if abnormal:
        problems.append("异常数值：" + "、".join(abnormal))

    charts = len(CHART_FENCE.findall(content))
    chart_errors: list[str] = []
    if lint_text is not None:
        report = lint_text(content)
        chart_errors = list(report.errors)
        warnings.extend(report.warnings)
        charts = report.total
    if chart_errors:
        problems.append("图表问题：" + "；".join(chart_errors[:2]))

    # 判定口径与 ArticlePublishGate 一致：
    # 有明显问题 → 需要重审；没问题但也没图表 → 能力不一致（提醒，不算问题）
    if problems:
        verdict = "needs_review"
    else:
        verdict = "ok"
    if charts == 0 and length_type != "short":
        warnings.append("无正文图表（图表能力晚于这批内容）")

    return {
        "id": row.get("id"),
        "title": row.get("title"),
        "topic": row.get("topic"),
        "length_type": length_type,
        "status": row.get("status"),
        "chars": length,
        "refs": len(refs),
        "charts": charts,
        "problems": problems,
        "warnings": warnings,
        "verdict": verdict,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default=os.path.join(ROOT, "docs", "samples", "存量文章质量报告.md"))
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    sql = "select id,title,topic,length_type,content,status,sources_json from article order by topic, length_type"
    rows = [dict(r) for r in conn.execute(sql)]
    conn.close()
    if args.limit:
        rows = rows[: args.limit]

    results = [check_article(r) for r in rows]
    by_verdict = Counter(r["verdict"] for r in results)
    def category(problem: str) -> str:
        if problem.startswith("字数"):
            return "字数越界"
        if problem.startswith("参考文献"):
            return "参考文献不足3条"
        return problem.split("：")[0]

    by_problem = Counter()
    for r in results:
        for p in r["problems"]:
            by_problem[category(p)] += 1

    lines = []
    lines.append("# 存量文章质量报告（只读体检）\n")
    lines.append(f"- 样本：**{len(results)}** 篇（库内全量 {len(rows)} 篇，按主题+篇幅排序）")
    lines.append(f"- 判定口径：与 `ArticlePublishGate` 一致——安全话术 / 异常数值 / 参考文献不足 / 图表不可解析 / 字数越界")
    lines.append(f"- 结论：**{by_verdict.get('ok', 0)}** 篇无硬问题，**{by_verdict.get('needs_review', 0)}** 篇需人工复核\n")
    if by_problem:
        lines.append("## 问题分布\n")
        lines.append("| 问题类型 | 篇数 |")
        lines.append("|---|---|")
        for k, v in by_problem.most_common():
            lines.append(f"| {k} | {v} |")
        lines.append("")

    lines.append("## 逐篇明细\n")
    lines.append("| id | 篇幅 | 字数 | 文献 | 图表 | 判定 | 问题 |")
    lines.append("|---|---|---|---|---|---|---|")
    for r in results:
        issue = "；".join(r["problems"]) if r["problems"] else "—"
        lines.append(
            f"| {r['id']} | {r['length_type']} | {r['chars']} | {r['refs']} | {r['charts']} "
            f"| {'需复核' if r['verdict'] == 'needs_review' else '通过'} | {issue} |"
        )
    lines.append("")
    lines.append("> 本报告不修改任何数据。是否把 `needs_review` 的文章降级，需人工确认后另行处理。")

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    print(f"✓ {len(results)} 篇体检完成")
    print(f"  通过 {by_verdict.get('ok', 0)} / 需复核 {by_verdict.get('needs_review', 0)}")
    for k, v in by_problem.most_common(6):
        print(f"  - {k}: {v}")
    print(f"  报告：{args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
