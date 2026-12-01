#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""从三档正文逆向还原母稿（供演示/对外咨询用）

为什么需要它
------------
`pipeline_v32` 只把母稿写进 `test_results/v32_pipeline/*.txt`，而入库走的是
Java 的 `ArticleSplitUtil.splitMotherDraft`——**库里只存三档正文，不存母稿**。
所以想拿"某篇已发布文章的母稿"去对照时，原稿其实已经不存在了。

但拆分是**确定性的字符串拼装**：

    速读卡 = INTRO + COMMON + CONCLUDE_FAST
    深度文 = INTRO + COMMON + DEEP_PLUS + CONCLUDE_DEEP
    综述文 = INTRO + COMMON + DEEP_PLUS + DEBATE + CONCLUDE_ALL

因此可以从三档正文反推各区块，并且**必须做一次 round-trip 校验**：
用还原出来的区块按同一规则重新拼装，三档必须与原正文逐字节相等。
校验不过就不输出——那种情况说明速读卡被 cleanShortContent 洗过（去大表格、
去机制段落），还原只能算近似，不能当母稿用。

用法：
  python scripts/reconstruct_mother_draft.py 73 74 75 --out docs/samples/mother-draft.md
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys

DB = os.path.join(os.path.dirname(__file__), "..", "backend-health", "data", "health.db")

H_CONCL = "## 结论"
H_DEEP = "## 深度拓展"
H_DEBATE = "## 学术争议"


def split_at(text: str, marker: str):
    """在 marker 处切成 (前, 后)；marker 归到后面一段"""
    i = text.rfind(marker)
    if i == -1:
        return text, ""
    return text[:i], text[i:]


def conclusion_of(text: str) -> str:
    """取出「## 结论」这一整块。

    结论块**自带标题**——母稿里模型就是把它写在【#CONCLUDE_FAST#】里的，
    拼装时直接接在 COMMON 后面。所以这里必须把标题一起带上，
    否则拼回去会少一行 "## 结论"。
    """
    i = text.find(H_CONCL)
    return text[i:].strip() if i != -1 else ""


def reconstruct(short: str, medium: str, long: str) -> dict:
    short, medium, long = short.strip(), medium.strip(), long.strip()

    # 1) 引言：三档共有的开头，切在第一个 ## 之前
    first_h = short.find("## ")
    if first_h == -1:
        raise ValueError("速读卡里找不到章节标题，无法定位 COMMON 的起点")
    intro = short[:first_h].strip()

    # 2) COMMON：从速读卡第一个标题到「## 结论」之前
    short_body = short[first_h:]
    short_main, _ = split_at(short_body, H_CONCL)
    common = short_main.strip()

    # 3) 三档各自的结论
    conclude_fast = conclusion_of(short)

    medium_main, medium_tail = split_at(medium, H_CONCL)
    conclude_deep = conclusion_of(medium_tail)
    # 深度拓展：medium 里 COMMON 之后、结论之前
    deep_start = medium_main.find(H_DEEP)
    if deep_start == -1:
        raise ValueError("深度文里找不到「## 深度拓展」")
    deep_plus = medium_main[deep_start:].strip()

    long_main, long_tail = split_at(long, H_CONCL)
    conclude_all = conclusion_of(long_tail)
    debate_start = long_main.find(H_DEBATE)
    if debate_start == -1:
        raise ValueError("综述文里找不到「## 学术争议」")
    debate = long_main[debate_start:].strip()

    blocks = {
        "ALL_INTRO": intro,
        "COMMON": common,
        "DEEP_PLUS": deep_plus,
        "DEBATE_ZONE": debate,
        "CONCLUDE_FAST": conclude_fast,
        "CONCLUDE_DEEP": conclude_deep,
        "CONCLUDE_ALL": conclude_all,
    }

    # 4) round-trip：按 Java 侧同一套规则重新拼装，必须逐字节相等
    def j(*parts):
        return "\n\n".join(p for p in parts if p and p.strip()).strip()

    checks = {
        "short": (j(intro, common, conclude_fast), short),
        "medium": (j(intro, common, deep_plus, conclude_deep), medium),
        "long": (j(intro, common, deep_plus, debate, conclude_all), long),
    }
    bad = [k for k, (got, want) in checks.items() if got != want]
    if bad:
        raise SystemExit(
            f"round-trip 校验失败（{', '.join(bad)}）：还原不出原文，"
            "说明速读卡被清洗过或原文非本流水线产出，不能当母稿用"
        )
    return blocks


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs=3, type=int, help="short medium long 三篇文章 id（按此顺序）")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = {}
    for aid in args.ids:
        r = conn.execute("select * from article where id=?", (aid,)).fetchone()
        if not r:
            raise SystemExit(f"article {aid} 不存在")
        rows[r["length_type"]] = dict(r)
    conn.close()

    if set(rows) != {"short", "medium", "long"}:
        raise SystemExit(f"三个 id 的 length_type 必须是 short/medium/long，实际 {sorted(rows)}")

    b = reconstruct(rows["short"]["content"], rows["medium"]["content"], rows["long"]["content"])
    meta_row = rows["long"]

    refs = []
    try:
        refs = json.loads(meta_row.get("sources_json") or "[]")
    except json.JSONDecodeError:
        refs = []

    out = []
    # 库里的标题带【速读卡】【深度文】【综述文】后缀（三行各一份），母稿里没有
    base_title = re.sub(r"【[^】]*】", "", meta_row["title"]).strip()

    out.append("【#META#】")
    out.append(f"标题：{base_title}")
    out.append(f"人群标签：{meta_row['audience']}")
    out.append(f"分类：{meta_row['category']}")
    out.append("阅读时长_速读：约1分钟")
    out.append("阅读时长_深度：约3分钟")
    out.append("阅读时长_综述：约5分钟")
    out.append("权威来源：中国居民膳食指南2022、WHO/FAO国际指南、相关营养学研究")
    out.append("")
    out.append("【#ALL_INTRO#】")
    out.append(b["ALL_INTRO"])
    out.append("")
    # 三层摘要取各自那一行：库里 summary_short/medium/long 三列被写成了同一个值，
    # 真正区分篇幅的是每行的 summary 列
    tier_summary = {
        "SUMMARY_FAST": rows["short"].get("summary") or "",
        "SUMMARY_DEEP": rows["medium"].get("summary") or "",
        "SUMMARY_ALL": rows["long"].get("summary") or "",
    }
    for tag in ("SUMMARY_FAST", "SUMMARY_DEEP", "SUMMARY_ALL"):
        out.append(f"【#{tag}#】")
        out.append(tier_summary[tag].strip())
        out.append("")
    out.append("【#COMMON_BEGIN#】")
    out.append(b["COMMON"])
    out.append("【#COMMON_END#】")
    out.append("")
    out.append("【#DEEP_PLUS_BEGIN#】")
    out.append(b["DEEP_PLUS"])
    out.append("【#DEEP_PLUS_END#】")
    out.append("")
    out.append("【#DEBATE_ZONE_BEGIN#】")
    out.append(b["DEBATE_ZONE"])
    out.append("【#DEBATE_ZONE_END#】")
    out.append("")
    for tag, key in (("CONCLUDE_FAST", "CONCLUDE_FAST"), ("CONCLUDE_DEEP", "CONCLUDE_DEEP"), ("CONCLUDE_ALL", "CONCLUDE_ALL")):
        out.append(f"【#{tag}#】")
        out.append(b[key])
        out.append("")
    out.append("【#REF_LIST#】")
    for i, ref in enumerate(refs, 1):
        # 库里 sources_json 的每条已经带 "[1] " 前缀，再拼一次会变成 [1] [1]
        body = re.sub(r"^\[\d+\]\s*", "", str(ref)).strip()
        out.append(f"[{i}] {body}")
    out.append("")

    header = (
        "<!--\n"
        "由三档正文逆向还原（scripts/reconstruct_mother_draft.py），已通过 round-trip 校验：\n"
        f"用本文件的区块按 ArticleSplitUtil 规则重新拼装，三档正文与库中 id {args.ids[0]}/{args.ids[1]}/{args.ids[2]} 逐字节一致。\n"
        "原始母稿未落盘（pipeline 只写 test_results，入库只存三档），所以这不是流水线的原始文件。\n"
        "-->\n\n"
    )
    text = header + "\n".join(out)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(text)

    print(f"✓ round-trip 通过（三档均可由该母稿精确重建）")
    print(f"✓ 已写出 {args.out}（{len(text)} 字）")
    print(f"  INTRO {len(b['ALL_INTRO'])} · COMMON {len(b['COMMON'])} · DEEP {len(b['DEEP_PLUS'])}"
          f" · DEBATE {len(b['DEBATE_ZONE'])} · 结论 {len(b['CONCLUDE_FAST'])}/{len(b['CONCLUDE_DEEP'])}/{len(b['CONCLUDE_ALL'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
