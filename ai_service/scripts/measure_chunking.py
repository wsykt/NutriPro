# -*- coding: utf-8 -*-
"""切分粒度对比：不同 max_chunk_chars / 去重口径下的 BM25 检索表现。

为什么用 BM25 而不是向量
------------------------
`ChunkRetriever` 的 BM25 是纯 Python，3702 条索引 + 108 题检索在几秒内完成。
向量要加载 bge、编码 3702 条约 10 分钟 —— 调参阶段根本等不起。

而且切分粒度的主要影响是**关键词密度**，这正是 BM25 直接测的东西。
向量侧会被 512 token 截断放大，但方向一致（切细了截断损失更小）。

比什么
------
1. chunk 长度分布（多少条超过 BERT 的 512 token 上限）
2. Hit@5 chunk 级（严格：必须命中具体定位串）
3. Hit@5 文件级（宽松：命中同一文件即可）
4. 两种去重口径：
   - `id`     同 id 才去重（现状）
   - `anchor` 同 path+anchor 去重（切细后防止一个 anchor 灌满 top5）

用法
----
    python scripts/measure_chunking.py --md-dir <md> --mapping <m.json> --dataset <t7.json>
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from eval.knowledge_gate import ref_key, usable_evidence  # noqa: E402
from kb_forge.chunk_retriever import ChunkRetriever  # noqa: E402
from scripts.build_kb_chunks import build, load_mapping  # noqa: E402

TOP_K = 5


def _stats(chunks: List[Any]) -> Dict[str, Any]:
    lens = sorted(len(c.text) for c in chunks)
    return {
        "count": len(chunks),
        "median": statistics.median(lens),
        "p90": lens[int(len(lens) * 0.9)],
        "p99": lens[int(len(lens) * 0.99)],
        "max": lens[-1],
        # BERT 类模型的 512 token 上限，中文约等于 500~600 字
        "over_512": sum(1 for n in lens if n > 512),
        "over_3000": sum(1 for n in lens if n > 3000),
        # 被截断的字符占比：直接反映"多少内容对向量检索不可见"
        # BGE 上限 512 token，中文约 1 字 1 token。
        # 这里算的是"被截掉、对向量检索不可见"的字符占比。
        "truncated_chars_ratio": round(
            sum(max(0, n - 512) for n in lens) / max(1, sum(lens)), 4),
    }


def _as_retriever_chunks(chunks: List[Any]) -> List[Dict[str, Any]]:
    return [{"id": c.id, "path": c.path, "anchor": c.anchor,
             "text": f"{c.anchor} {c.text}"} for c in chunks]


def evaluate(chunks: List[Any], cases: List[Dict[str, Any]], *,
             dedup: str) -> Dict[str, Any]:
    retriever = ChunkRetriever(_as_retriever_chunks(chunks))

    by_id = {c.id: c for c in chunks}
    evidence = usable_evidence(cases)
    hit_chunk = 0
    hit_file = 0
    rows = []
    for case in evidence:
        res = retriever.search(case["query"], top_k=TOP_K, dedup=dedup)
        got_ids = [r.id for r in res]
        relevant = {ref_key(x) for x in (case.get("relevant_ids") or [])}
        relevant_files = {x.partition("#")[0] for x in (case.get("relevant_ids") or [])}

        got_chunk_keys = {ref_key(i) for i in got_ids}
        got_files = {by_id[i].path for i in got_ids if i in by_id}
        ok_chunk = bool(relevant & got_chunk_keys)
        ok_file = bool(relevant_files & got_files)
        hit_chunk += ok_chunk
        hit_file += ok_file
        rows.append({"id": case["id"], "hit_chunk": ok_chunk, "hit_file": ok_file})

    n = len(evidence) or 1
    return {
        "dedup": dedup,
        "questions": len(evidence),
        "hit5_chunk": round(hit_chunk / n, 4),
        "hit5_file": round(hit_file / n, 4),
        "rows": rows,
    }


def run(md_dir: str, mapping: Optional[str], dataset: str,
        configs: List[Dict[str, Any]]) -> Dict[str, Any]:
    data = json.loads(Path(dataset).read_text(encoding="utf-8"))
    cases = data["items"] if isinstance(data, dict) else data
    mp = load_mapping(mapping)

    results = []
    for cfg in configs:
        chunks = build(md_dir, mp,
                       max_chunk_chars=cfg["cap"],
                       cap_kinds=cfg["kinds"],
                       strict=cfg.get("strict", True))
        entry = {"label": cfg["label"], "max_chunk_chars": cfg["cap"],
                 "cap_kinds": sorted(cfg["kinds"]) if cfg["kinds"] else "all",
                 "strict": cfg.get("strict", True),
                 "size": _stats(chunks)}
        for dedup in ("id", "part", "anchor"):
            r = evaluate(chunks, cases, dedup=dedup)
            r.pop("rows")
            entry[dedup] = r
        results.append(entry)
        s = entry["size"]
        print(f"[{cfg['label']}] {s['count']} 条, p90={s['p90']}, "
              f"max={s['max']}, 截断字符占比={s['truncated_chars_ratio']:.1%}")
        for d in ("id", "part", "anchor"):
            print(f"    {d:6s} 去重: chunk={entry[d]['hit5_chunk']:.1%} "
                  f"file={entry[d]['hit5_file']:.1%}")

    return {"md_dir": md_dir, "dataset": dataset, "top_k": TOP_K,
            "questions": len(usable_evidence(cases)), "configs": results}


def parse_configs(spec: str) -> List[Dict[str, Any]]:
    """`label:cap:kinds` 用 `;` 分隔；kinds 写 `page` 或 `all`。"""
    out = []
    for chunk in spec.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = chunk.split(":")
        label, cap, kinds = parts[0], parts[1], parts[2]
        # 第 4 段可选：`loose` 表示用历史的软上限（2 倍）复现基线
        loose = len(parts) > 3 and parts[3] == "loose"
        out.append({
            "label": label,
            "cap": None if cap in ("0", "none") else int(cap),
            "kinds": {"page"} if kinds == "page" else None,
            "strict": not loose,
        })
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="切分粒度对比（BM25，离线）")
    ap.add_argument("--md-dir", required=True)
    ap.add_argument("--mapping")
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--configs",
                    default="现状:600:page:loose;全切400:400:all;全切300:300:all",
                    help="label:cap:kinds 用 ; 分隔，kinds = page|all")
    ap.add_argument("--out")
    args = ap.parse_args()

    r = run(args.md_dir, args.mapping, args.dataset, parse_configs(args.configs))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(r, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        print(f"\n已写入：{args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
