# -*- coding: utf-8 -*-
"""对齐缺口诊断（T7）。

对每条对不上的引用，回答三个问题：

1. 引用的**文件**存在吗？（路径错 → 题库问题）
2. 该文件里有没有**相近的文字**？（有 → 切分粒度不够，我能修）
3. 相似度最高的 chunk 长什么样？（没有 → 语料缺内容，要补原文）

分类结果决定谁来修：
- `path_missing`     → 题库路径写错，题库维护者改
- `anchor_too_fine`  → 切分不够细，我改切分器
- `text_absent`      → 语料里确实没有这段，要补原文
- `format_mismatch`  → 表述不同（同义/表格/换行），需要人工确认

用法
----
    python scripts/diagnose_alignment.py --md-dir <md> --mapping <mapping.json> --dataset <json>
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.build_kb_chunks import (  # noqa: E402
    anchor_keywords,
    build,
    load_mapping,
    normalize_anchor,
)

RE_CJK = re.compile(r"[\u4e00-\u9fff]")


def similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


def diagnose(md_dir: str, mapping_path: str | None, dataset: str) -> Dict[str, Any]:
    mapping = load_mapping(mapping_path)
    chunks = build(md_dir, mapping)
    by_path: Dict[str, List[Any]] = {}
    for c in chunks:
        by_path.setdefault(c.path, []).append(c)
    by_id = {c.id for c in chunks}

    from eval.knowledge_gate import load_dataset
    items = load_dataset(dataset)["items"]

    results: List[Dict[str, Any]] = []
    for item in items:
        if item.get("type") != "evidence" or item.get("status") == "blocked":
            continue
        for rid in item.get("relevant_ids") or []:
            if rid in by_id:
                continue
            path, _, anchor = rid.partition("#")
            a = normalize_anchor(anchor)
            kws = anchor_keywords(anchor)
            same_path = by_path.get(path, [])

            if not same_path:
                results.append({
                    "case": item["id"], "ref": rid, "kind": "path_missing",
                    "hint": "该路径下没有任何 chunk —— 文件名或目录对不上",
                    "closest": None,
                })
                continue

            # 已经能被内容匹配的，不算缺口（这里只处理真对不上的）
            # 与 build_kb_chunks 保持一致：任一关键词命中即算覆盖
            if any(k in c.text for c in same_path for k in kws):
                continue

            # 在同类文件里找最像的一段
            best, best_score = None, 0.0
            for c in same_path:
                s = similarity(a, c.anchor)
                if s > best_score:
                    best, best_score = c, s
            # 也按正文找
            if best_score < 0.5:
                for c in same_path:
                    for line in c.text.splitlines():
                        s = similarity(a, normalize_anchor(line))
                        if s > best_score:
                            best, best_score = c, s
                            best_line = line
                        else:
                            best_line = None

            if best_score >= 0.6:
                kind = "format_mismatch"
                hint = f"同文件里有相似条目（{best_score:.0%}），表述不同"
            elif kws:
                kind = "anchor_too_fine"
                hint = f"关键词 {kws} 在文件里找不到精确位置，可能被切碎或跨块"
            else:
                kind = "text_absent"
                hint = "anchor 里没有可用的中文关键词，且无相近条目"

            results.append({
                "case": item["id"],
                "ref": rid,
                "kind": kind,
                "hint": hint,
                "keywords": kws,
                "closest_anchor": best.anchor if best else None,
                "closest_score": round(best_score, 3),
                "closest_text": (best.text[:160] if best else None),
            })

    return {
        "total_missing": len(results),
        "by_kind": dict(Counter(r["kind"] for r in results)),
        "items": results,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="对齐缺口诊断")
    ap.add_argument("--md-dir", required=True)
    ap.add_argument("--mapping")
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--out")
    args = ap.parse_args()

    r = diagnose(args.md_dir, args.mapping, args.dataset)

    print(f"对不上的引用：{r['total_missing']} 条")
    print("按原因分类：")
    for k, v in sorted(r["by_kind"].items(), key=lambda x: -x[1]):
        print(f"  {k:18} {v}")

    print("\n明细：")
    for it in r["items"]:
        print(f"\n[{it['kind']}] {it['case']}  {it['ref']}")
        print(f"  {it['hint']}")
        if it.get("closest_anchor"):
            print(f"  最相近: {it['closest_anchor']} ({it['closest_score']:.0%})")

    if args.out:
        Path(args.out).write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写入 {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
