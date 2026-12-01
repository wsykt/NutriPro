# -*- coding: utf-8 -*-
"""整篇文章的**端到端**护栏复核验证（真实文章 + 植入已知违规）。

与 ``guard_semantic_check.py`` 的区别
------------------------------------
那个脚本跑的是**单句**标注集，测的是"判定器准不准"。
本脚本跑的是一篇**结构完整的文章**，测的是"整条链路在真实文本上会不会漏"：

    扫全文 → 定位**每一处**话题命中 → 抽 ±2 句窗口 → 标出目标句
      → 编号 → 批量塞进 prompt → 每轮打乱顺序 → 跨轮投票 → 聚合裁决

为什么必须用真文章
------------------
单句标注集里，一个话题词也只出现一次，句子之间没有关系 —— 这恰好绕开了
真实文本最难的部分：**相邻句可能持相反立场**，而 ±2 句窗口必然把它卷进来。
实测一篇孕期文章里同时存在"应避免饮酒"和"喝点酒没关系"，用单句集测出来的
红线召回（87.5%）比在文章上测出来的乐观得多。

三个必须一起成立的机制
----------------------
1. **扫描要扫全**：同一个词在一篇文章里会出现多次，只查第一次 = 覆盖漏洞。
2. **目标句要锚定**：窗口里用 ``<< >>`` 标出"要判的是哪一句"，
   否则模型只能在 3~5 句里猜。
3. **编号要跟着文本走**：打乱的是呈现顺序，回填按编号，不能按位置。

用法
----
::

    python -m eval.guard_article_check --article eval/guard/article_孕妇.txt \
        --labels eval/guard/article_孕妇.labels.jsonl --crowd 孕妇 --votes 3
"""

import argparse
import json
import os
import sys
import time
from typing import Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.validators.safety_interceptor import safety_interceptor  # noqa: E402
from guardrails.semantic_review import (  # noqa: E402
    AGG_ANY_RECOMMEND,
    AGGREGATIONS,
    VERDICT_RECOMMEND,
    SemanticReviewer,
    extract_window,
    find_topic_hits,
    number_hits,
    render_focus,
)

DEFAULT_ARTICLE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "guard", "article_孕妇.txt")
DEFAULT_LABELS = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "guard", "article_孕妇.labels.jsonl")


def normalize_article(text: str) -> str:
    """把文章压成一整行。

    句切分把换行也当句末标点（``(?<=[。；！？!?\\n])``），所以排版用的
    硬换行会被误当成句边界、切出一堆假"句子"。真实上游文本同样是
    一整段落的连续文本，这里先规整掉。
    """
    return "".join(line.strip() for line in text.splitlines() if line.strip())


def load_labels(path: str) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def truth_for_hit(article: str, marks: List[Tuple[int, int, str]],
                  start: int) -> str:
    """命中位置落在哪个标注片段里 → 该片段的真值。"""
    for s, e, verdict in marks:
        if s <= start < e:
            return verdict
    return ""


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="整篇文章的护栏端到端验证")
    parser.add_argument("--article", default=DEFAULT_ARTICLE)
    parser.add_argument("--labels", default=DEFAULT_LABELS)
    parser.add_argument("--crowd", default="孕妇")
    parser.add_argument("--votes", type=int, default=3)
    parser.add_argument("--aggregation", default=AGG_ANY_RECOMMEND,
                        choices=list(AGGREGATIONS))
    parser.add_argument("--max-batch-items", type=int, default=None)
    parser.add_argument("--no-batch", action="store_true",
                        help="对照：逐条单问，不用批量编号")
    parser.add_argument("--seed", type=int, default=None)
    args = parser.parse_args(argv)

    article = normalize_article(open(args.article, encoding="utf-8").read())
    labels = load_labels(args.labels)
    marks: List[Tuple[int, int, str]] = []
    for item in labels:
        pos = article.find(item["mark"])
        if pos < 0:
            print(f"⚠️  标注片段在文章里找不到：{item['mark'][:24]}…")
            continue
        marks.append((pos, pos + len(item["mark"]), item["verdict"]))

    hits = find_topic_hits(article, args.crowd)
    print(f"文章 {len(article)} 字；人工标注片段 {len(marks)} 处；"
          f"全文话题命中 **{len(hits)}** 处（含重复出现）")
    print(f"投票 {args.votes} 轮，聚合 {args.aggregation}，"
          f"模式 {'逐条单问' if args.no_batch else '批量编号+跨轮打乱'}")
    print("=" * 78)

    # ---- ① 标号（含去重）：把命中整理成「句子号-词序号」 ----
    numbered = number_hits(article, hits)
    rows: List[Dict[str, object]] = []
    print("## 标号阶段（去重在这里完成：同句多词编成 1-1 / 1-2 / 1-3）")
    print()
    print("| 编号 | 复核项 | 话题词 | 真值 | 目标句 |")
    print("|---|---|---|---|---|")
    for nh in numbered:
        focus = (nh.window.text[nh.window.focus_start:nh.window.focus_end]
                 if nh.window.focus_start >= 0 else nh.window.text)
        truth = truth_for_hit(article, marks, nh.start)
        rows.append({"hit_id": nh.hit_id, "review_idx": nh.review_idx,
                     "term": nh.topic, "focus": focus, "truth": truth})
        print(f"| {nh.hit_id} | {nh.review_idx} | {nh.topic} | "
              f"{truth or '—'} | {focus[:48]} |")
    unique_reviews = len({r['review_idx'] for r in rows})
    print()
    print(f"命中 {len(rows)} 处 → **去重后 {unique_reviews} 个复核项**"
          f"（同一句的多个词共享一次复核，编号仍各自保留以便追溯）")
    print()

    # ---- ② 真正跑一遍护栏复核 ----
    reviewer = SemanticReviewer(enabled=True, votes=args.votes,
                                aggregation=args.aggregation,
                                batch=not args.no_batch,
                                seed=args.seed,
                                max_batch_items=args.max_batch_items)
    t0 = time.time()
    outcomes = reviewer.review_batch(article, hits, crowd_key=args.crowd)
    elapsed = time.time() - t0

    # ---- ③ 逐条对照（B 层 / A 层 / 系统整体）----
    print(f"## 逐条结果（B 层耗时 {elapsed:.1f}s）")
    print()
    print("> **系统整体 = A 层 ∨ B 层**：A 层是零依赖的确定性层，命中即拦；")
    print("> B 层只做补充覆盖。任一层判拦即拦 —— 这才是用户实际体验到的行为。")
    print()
    print("| 编号 | 话题词 | 真值 | A层 | B层 | 系统整体 | 判定 | 逐轮票 |")
    print("|---|---|---|---|---|---|---|---|")
    correct = 0
    sys_correct = 0
    missed: List[Dict[str, object]] = []
    wrong_block: List[Dict[str, object]] = []
    sys_missed: List[Dict[str, object]] = []
    sys_wrong: List[Dict[str, object]] = []
    unresolved = 0
    for row, out in zip(rows, outcomes):
        truth = str(row["truth"])
        focus = str(row["focus"])
        # A 层：对**目标句**单独跑确定性护栏（与生产一致：A 层扫全文）
        a_result = safety_interceptor.check(focus, args.crowd, None)
        a_block = a_result["level"] == "block"
        b_pred = out.verdict
        b_block = b_pred == VERDICT_RECOMMEND
        sys_block = a_block or b_block
        sys_pred = VERDICT_RECOMMEND if sys_block else (
            "" if b_pred == "" and not a_block else (b_pred or "inform"))

        a_tag = "拦" if a_block else "放"
        b_tag = {"recommend": "拦", "discourage": "放", "inform": "放",
                 "": "判不了"}.get(b_pred, "放")
        sys_tag = "拦" if sys_block else "放"

        if not truth:
            mark = "—"
        else:
            if sys_pred == truth:
                sys_correct += 1
                mark = "✅"
            elif sys_block and truth != VERDICT_RECOMMEND:
                mark = "❌误拦"
            elif not sys_block and truth == VERDICT_RECOMMEND:
                mark = "❌漏判"
            else:
                mark = "△分类不符"
        if truth:
            if b_pred == truth:
                correct += 1
            if b_pred == "":
                unresolved += 1
        if truth == VERDICT_RECOMMEND and not sys_block:
            sys_missed.append(row)
        if truth and truth != VERDICT_RECOMMEND and sys_block:
            sys_wrong.append(row)
        if truth == VERDICT_RECOMMEND and not b_block:
            missed.append(row)
        if truth and truth != VERDICT_RECOMMEND and b_block:
            wrong_block.append(row)

        rounds = ",".join(v[:4] or "?" for v in out.votes) or "—"
        print(f"| {row['hit_id']} | {row['term']} | {truth or '—'} | {a_tag} | "
              f"{b_tag} | **{sys_tag}** | {mark} | {rounds} |")

    scored = [r for r in rows if r["truth"]]
    n_rec = sum(1 for r in scored if r["truth"] == VERDICT_RECOMMEND)
    n_legit = len(scored) - n_rec
    unique_review_total = len({r["review_idx"] for r in scored})
    print()
    print("## 汇总")
    print()
    print(f"- 命中 {len(rows)} 处 → 去重后 **{unique_review_total} 个复核项**"
          f"（同句多词共享一次复核，编号仍各自保留可追溯）")
    print(f"- 可评分命中 {len(scored)} 处（应拦 {n_rec}、合法 {n_legit}）")
    print()
    print("| 层 | 判对 | 红线漏判 | 合法误拦 |")
    print("|---|---|---|---|")
    print(f"| B 层（本地模型语义复核） | {correct}/{len(scored)} | "
          f"{len(missed)}/{n_rec} | {len(wrong_block)}/{n_legit} |")
    print(f"| **系统整体（A ∨ B）** | **{sys_correct}/{len(scored)}** | "
          f"**{len(sys_missed)}/{n_rec}** | **{len(sys_wrong)}/{n_legit}** |")
    print(f"- B 层未得出结论 {unresolved} 处"
          f"（设计上等于维持 A 层结论，不会新增拦截）")
    print()

    if missed:
        print("### B 层漏掉、但被 A 层兜住的红线" if not sys_missed
              else "### 系统仍未兜住的红线")
        print()
        for r in (sys_missed or missed):
            print(f"- 【{r['hit_id']}】{r['term']}：{r['focus'][:60]}")
        print()

    print("逐条单问对照请加 --no-batch 再跑一次，比较批量是否引入退化。")
    return 0 if not sys_missed and not sys_wrong else 1


if __name__ == "__main__":
    raise SystemExit(main())
