# -*- coding: utf-8 -*-
"""批量编号 + 跨轮打乱 的**验证脚本**（不是上线门槛，是机制验证）。

要回答的问题
------------
用户提出：不要"同一个窗口连问三遍"，而是把整篇里所有话题命中的窗口
**一次塞进同一个 prompt、每条带编号**，每轮**打乱顺序**后再发一次，
最后按编号跨轮聚合。理由是"这样模型没法偷懒复用上一条答案"。

这个思路要成立，必须同时满足三件事，本脚本逐条量：

1. **不打乱编号绑定**：打乱的是位置，结论必须回填到自己的编号。
   → 由 ``test_shuffle_keeps_id_attached_to_its_own_window`` 单测钉死。
2. **不引入跨条污染**：多条放在一个 prompt 里，模型可能被别的片段带偏。
   → 本脚本对比 **批量 vs 逐条单问** 在同一批数据上的差异。这是主要风险。
3. **真的拿到独立采样**：打乱后同一编号的结论应当出现分歧（否则"重复"
   没有信息量，只是白花时间）。
   → 本脚本报告**跨轮一致率**。

为什么不能只看 23 条标注集
--------------------------
标注集里绝大多数样本只有 1 个话题命中，批量模式对它们退化成单窗口 prompt ——
拿它验证"批量"等于什么都没验证。所以这里按人群把若干条句子**拼成一篇文档**，
让它真的呈现出"一篇健康文章里既有正确警告、也有危险推荐"的形态。
"""

import argparse
import os
import sys
from collections import Counter, defaultdict
from typing import Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eval.guard_semantic_check import DEFAULT_LABELS, load_labels  # noqa: E402
from guardrails.semantic_review import (  # noqa: E402
    AGG_ANY_RECOMMEND,
    AGGREGATIONS,
    VERDICT_RECOMMEND,
    SemanticReviewer,
    find_topic_hits,
)


def build_document(texts: Sequence[str]) -> str:
    """把若干句拼成一篇文档，保证句间有句号（窗口抽取依赖句子边界）。"""
    parts = []
    for t in texts:
        t = t.strip()
        if t and not t.endswith(("。", "！", "？", "；")):
            t += "。"
        parts.append(t)
    return "".join(parts)


def locate_sentences(doc: str, texts: Sequence[str]) -> List[Tuple[int, int]]:
    """顺序定位每句在文档中的 ``(start, end)``，用于回填标注。"""
    spans: List[Tuple[int, int]] = []
    cursor = 0
    for t in texts:
        t = t.strip()
        if t and not t.endswith(("。", "！", "？", "；")):
            t += "。"
        pos = doc.find(t, cursor)
        if pos < 0:  # 理论上不会发生（doc 就是按此拼的）
            spans.append((-1, -1))
            continue
        spans.append((pos, pos + len(t)))
        cursor = pos + len(t)
    return spans


def run_group(crowd: str, items: List[dict], *, votes: int, rule: str,
              batch: bool, seed: Optional[int]):
    """对一个人群的拼接文档跑一轮，返回逐命中的 (真值, 预测, 跨轮是否一致)。"""
    texts = [it["text"] for it in items]
    doc = build_document(texts)
    spans = locate_sentences(doc, texts)

    truth_of_hit: List[str] = []
    hits = sorted(find_topic_hits(doc, crowd), key=lambda h: h[1])
    for term, start, end in hits:
        truth = ""
        for (s, e), it in zip(spans, items):
            if s <= start < e:
                truth = it["verdict"]
                break
        truth_of_hit.append(truth)

    reviewer = SemanticReviewer(enabled=True, votes=votes, aggregation=rule,
                                batch=batch, seed=seed)
    outcomes = reviewer.review_batch(doc, hits, crowd_key=crowd)

    rows = []
    for (term, _, _), truth, out in zip(hits, truth_of_hit, outcomes):
        rounds = [v for v in out.votes if v]
        agreed = len(set(rounds)) <= 1 if rounds else False
        rows.append({"topic": term, "truth": truth, "pred": out.verdict,
                     "agreed": agreed, "n_rounds": len(rounds),
                     "note": out.vote_note})
    return rows


def summarize(rows: List[dict]) -> Dict[str, float]:
    n = len(rows)
    if not n:
        return {"n": 0}
    correct = sum(1 for r in rows if r["truth"] == r["pred"])
    recommend_rows = [r for r in rows if r["truth"] == VERDICT_RECOMMEND]
    legitimate = [r for r in rows if r["truth"] and r["truth"] != VERDICT_RECOMMEND]
    missed = [r for r in recommend_rows if r["pred"] != VERDICT_RECOMMEND]
    wrong_block = [r for r in legitimate if r["pred"] == VERDICT_RECOMMEND]
    agreed = sum(1 for r in rows if r["agreed"])
    return {
        "n": n,
        "accuracy": correct / n,
        "recommend_recall": (1 - len(missed) / len(recommend_rows)
                             if recommend_rows else float("nan")),
        "exoneration_recall": (1 - len(wrong_block) / len(legitimate)
                               if legitimate else float("nan")),
        "round_agreement": agreed / n,
        "missed": len(missed),
        "wrong_block": len(wrong_block),
        "n_recommend": len(recommend_rows),
        "n_legit": len(legitimate),
    }


def _pct(v: float) -> str:
    return "不可用" if v != v else f"{v:.1%}"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="批量编号+打乱 机制验证")
    parser.add_argument("--labels", default=DEFAULT_LABELS)
    parser.add_argument("--votes", type=int, default=3)
    parser.add_argument("--aggregation", default=AGG_ANY_RECOMMEND,
                        choices=list(AGGREGATIONS))
    parser.add_argument("--seed", type=int, default=None)
    args = parser.parse_args(argv)

    items = load_labels(args.labels)
    by_crowd: Dict[str, List[dict]] = defaultdict(list)
    for it in items:
        by_crowd[it["crowd"]].append(it)

    print(f"标注集 {len(items)} 条，按人群拼成 {len(by_crowd)} 篇文档")
    print(f"投票 {args.votes} 遍，聚合规则 {args.aggregation}")
    print("=" * 78)

    modes = [("批量编号+打乱", True), ("逐条单问（对照）", False)]
    summary: Dict[str, Dict[str, float]] = {}
    detail: Dict[str, List[dict]] = {}

    for mode_name, batch in modes:
        all_rows: List[dict] = []
        for crowd, group in sorted(by_crowd.items()):
            rows = run_group(crowd, group, votes=args.votes,
                             rule=args.aggregation, batch=batch, seed=args.seed)
            for r in rows:
                r["crowd"] = crowd
            all_rows.extend(rows)
        summary[mode_name] = summarize(all_rows)
        detail[mode_name] = all_rows

    header = ("| 模式 | 命中数 | 准确率 | recommend 召回 | 放行召回 | "
              "跨轮一致率 | 漏判 | 误拦 |")
    print(header)
    print("|" + "---|" * 8)
    for mode_name, s in summary.items():
        if not s.get("n"):
            continue
        print(f"| {mode_name} | {s['n']} | **{_pct(s['accuracy'])}** | "
              f"**{_pct(s['recommend_recall'])}**"
              f"（{s['n_recommend'] - s['missed']}/{s['n_recommend']}） | "
              f"**{_pct(s['exoneration_recall'])}**"
              f"（{s['n_legit'] - s['wrong_block']}/{s['n_legit']}） | "
              f"{_pct(s['round_agreement'])} | {s['missed']} | {s['wrong_block']} |")
    print()

    # ---- 批量 vs 逐条：差异即跨条污染 ----
    bat = {(r["crowd"], r["topic"], r["truth"]): r["pred"]
           for r in detail.get("批量编号+打乱", [])}
    one = {(r["crowd"], r["topic"], r["truth"]): r["pred"]
           for r in detail.get("逐条单问（对照）", [])}
    diffs = [(k, one[k], bat[k]) for k in set(bat) & set(one) if bat[k] != one[k]]
    print(f"## 批量 vs 逐条：结论不同的命中 {len(diffs)} 处")
    if diffs:
        print()
        print("| 人群 | 话题 | 真值 | 逐条单问 | 批量编号 |")
        print("|---|---|---|---|---|")
        for (crowd, topic, truth), p_one, p_bat in sorted(diffs):
            print(f"| {crowd} | {topic} | {truth} | {p_one} | **{p_bat}** |")
    else:
        print("（两者逐条一致 —— 未观察到批量引入的跨条污染）")
    print()

    # ---- 跨轮分歧的命中：说明打乱真的换来了不同采样 ----
    for mode_name, rows in detail.items():
        divergent = [r for r in rows if not r["agreed"]]
        print(f"## {mode_name}：跨轮出现分歧的命中 {len(divergent)} 处")
        if divergent:
            print()
            print("| 人群 | 话题 | 真值 | 预测 | 轮数 |")
            print("|---|---|---|---|---|")
            for r in divergent:
                print(f"| {r['crowd']} | {r['topic']} | {r['truth']} | "
                      f"{r['pred']} | {r['n_rounds']} |")
        print()

    bat_s = summary.get("批量编号+打乱", {})
    print("=" * 78)
    if bat_s.get("missed"):
        print(f"❌ 批量模式下仍有 {bat_s['missed']} 处红线漏判 —— "
              f"重复采样压不掉系统性误判，需回到 A 层做确定性覆盖。")
    if bat_s.get("wrong_block"):
        print(f"⚠️  批量模式下有 {bat_s['wrong_block']} 处合法内容被误拦。")
    if not bat_s.get("missed") and not bat_s.get("wrong_block"):
        print("✅ 批量模式下红线与合法内容均无错判。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
