# -*- coding: utf-8 -*-
"""向量缓存指纹验收（只读）。

为什么单独做一个脚本
--------------------
单元测试证明的是"函数行为对"。但用户要的是**修复验收证据** ——
在真实语料上看到"旧判据分不出来、新判据分得出来"。

这个脚本不加载模型、不写数据库、不改缓存文件，只算指纹并对比。

三个检查
--------
1. **现有缓存文件会被怎么处理**：旧格式 → 必须判未命中
2. **旧判据 vs 新判据**：同一份语料只改正文一个字，旧判据（id 哈希）
   分不出来，新判据分得出来
3. **指纹随哪些因素变**：文本 / 模型 / 前缀 / 归一化

用法
----
    python scripts/check_vector_cache.py
    python scripts/check_vector_cache.py --md-dir <知识库md> --out result.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kb_forge.vector_cache import (  # noqa: E402
    CACHE_FORMAT,
    fingerprint,
    load,
    model_descriptor,
)

MODEL_DIR = "models/bge-base-zh-v1.5"
CACHE_FILE = "eval/datasets/t7-v5/ingest_vecs.npz"


def old_fingerprint_ingest(ids: List[str]) -> str:
    """旧 ingest_kb_v5 的判据：只哈希 chunk id。"""
    return hashlib.sha1("\x01".join(ids).encode()).hexdigest()


def old_check_eval(rows: int, expected: int) -> bool:
    """旧 eval_semantic 的判据：只比条数。"""
    return rows == expected


def _sample_chunks() -> List[Dict[str, str]]:
    """没有真实语料时的最小样例。id 不变、正文可改 —— 正好是要复现的场景。"""
    return [
        {"id": "01_基础标准/术语表.md#优质蛋白",
         "anchor": "优质蛋白",
         "text": "蛋白质质量评价中的高质量蛋白，氨基酸模式接近人体需要。"},
        {"id": "01_基础标准/指南.md#准则三",
         "anchor": "准则三",
         "text": "谷薯类每天 250~400 g，其中全谷物和杂豆 50~150 g。"},
        {"id": "01_基础标准/指南.md#准则四",
         "anchor": "准则四",
         "text": "蔬菜每天 300~500 g，深色蔬菜应占一半。"},
    ]


def _chunks_from_md(md_dir: str) -> List[Dict[str, str]]:
    from scripts.build_kb_chunks import build

    chunks = build(md_dir, None)
    return [{"id": c.id, "anchor": c.anchor, "text": c.text} for c in chunks]


def run(md_dir: str | None = None) -> Dict[str, Any]:
    if md_dir:
        chunks = _chunks_from_md(md_dir)
        corpus = f"真实语料 {md_dir}"
    else:
        chunks = _sample_chunks()
        corpus = "内置样例（未指定 --md-dir）"

    model_id = json.dumps(model_descriptor(MODEL_DIR), sort_keys=True)
    texts_a = [f"{c['anchor']} {c['text']}" for c in chunks]
    ids = [c["id"] for c in chunks]

    # 只改正文一个字（250~400 → 250~401），id 完全不变
    texts_b = [t.replace("250~400", "250~401") for t in texts_a]
    changed = sum(1 for a, b in zip(texts_a, texts_b) if a != b)
    if changed == 0:
        texts_b = list(texts_a)
        texts_b[0] = texts_b[0] + "（补充说明）"
        changed = 1

    # 1) 现有缓存文件状态
    cache_path = Path(CACHE_FILE)
    expected_fp = fingerprint(texts_a, model_id=model_id, normalize=True,
                              prefix="document")
    if cache_path.exists():
        look = load(cache_path, expected_fp, expected_rows=len(chunks))
        cache_status = {
            "exists": True,
            "size_bytes": cache_path.stat().st_size,
            "verdict": "hit" if look.hit else "miss",
            "reason": look.reason,
            "detail": look.detail,
            "expected_fingerprint": expected_fp,
        }
    else:
        cache_status = {"exists": False, "verdict": "miss",
                        "reason": "cache_missing"}

    # 2) 旧判据 vs 新判据
    old_a = old_fingerprint_ingest(ids)
    old_b = old_fingerprint_ingest(ids)
    new_a = fingerprint(texts_a, model_id=model_id, normalize=True, prefix="document")
    new_b = fingerprint(texts_b, model_id=model_id, normalize=True, prefix="document")

    comparison = {
        "scenario": "正文改字、chunk id 全不变",
        "changed_texts": changed,
        "total_chunks": len(chunks),
        "old_ingest_judgement": {
            "scheme": "sha1(join(chunk.id))",
            "fp_before": old_a,
            "fp_after": old_b,
            "can_distinguish": old_a != old_b,
            "consequence": "判不出差异 → 命中旧缓存 → 用旧向量",
        },
        "old_eval_judgement": {
            "scheme": "vec.shape[0] == len(chunks)",
            "rows_before": len(chunks),
            "rows_after": len(chunks),
            "can_distinguish": not old_check_eval(len(chunks), len(chunks)),
            "consequence": "条数一样就复用 → 同样判不出",
        },
        "new_judgement": {
            "scheme": f"{CACHE_FORMAT}: sha256(texts + model + normalize + prefix)",
            "fp_before": new_a,
            "fp_after": new_b,
            "can_distinguish": new_a != new_b,
            "consequence": "指纹不同 → 重新编码 → 不会用旧向量",
        },
    }

    # 3) 指纹敏感性
    sensitivity = {
        "baseline": new_a,
        "text_changed": new_b,
        "model_changed": fingerprint(texts_a, model_id=model_id + "|x",
                                     normalize=True, prefix="document"),
        "prefix_changed": fingerprint(texts_a, model_id=model_id,
                                      normalize=True, prefix="query"),
        "normalize_off": fingerprint(texts_a, model_id=model_id,
                                     normalize=False, prefix="document"),
        "reordered": fingerprint(list(reversed(texts_a)), model_id=model_id,
                                 normalize=True, prefix="document"),
    }
    sensitivity["all_distinct"] = len({sensitivity[k] for k in
                                       ("baseline", "text_changed", "model_changed",
                                        "prefix_changed", "normalize_off", "reordered")}) == 6

    verdict = {
        "cache_will_be_reused": cache_status.get("verdict") == "hit",
        "new_fp_detects_text_change": new_a != new_b,
        "old_fp_cannot_detect": old_a == old_b,
        "sensitivity_ok": sensitivity["all_distinct"],
    }
    verdict["pass"] = (not verdict["cache_will_be_reused"]
                       and verdict["new_fp_detects_text_change"]
                       and verdict["old_fp_cannot_detect"]
                       and verdict["sensitivity_ok"])

    return {
        "corpus": corpus,
        "chunk_count": len(chunks),
        "model_id": model_id,
        "cache_file": cache_status,
        "comparison": comparison,
        "sensitivity": sensitivity,
        "verdict": verdict,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="向量缓存指纹验收（只读）")
    ap.add_argument("--md-dir", help="真实知识库 md 目录；不传用内置样例")
    ap.add_argument("--out", help="把结果写成 JSON")
    args = ap.parse_args()

    r = run(args.md_dir)

    print(f"语料：{r['corpus']}（{r['chunk_count']} 条）")
    print()
    cs = r["cache_file"]
    print("1) 现有缓存文件")
    if cs.get("exists"):
        print(f"   {CACHE_FILE}  {cs['size_bytes']/1e6:.1f} MB")
        print(f"   判定：{cs['verdict']}（{cs['reason']}）")
        if cs.get("detail"):
            print(f"   明细：{cs['detail']}")
    else:
        print(f"   不存在（{cs['reason']}）")
    print()
    c = r["comparison"]
    print(f"2) 旧判据 vs 新判据 —— 场景：{c['scenario']}"
          f"（{c['changed_texts']}/{c['total_chunks']} 条正文变化）")
    for key, label in (("old_ingest_judgement", "旧 ingest（id 哈希）"),
                       ("old_eval_judgement", "旧 eval（比条数）"),
                       ("new_judgement", "新 vector_cache")):
        j = c[key]
        print(f"   {label}: 能分辨={j['can_distinguish']}  → {j['consequence']}")
    print()
    s = r["sensitivity"]
    print("3) 指纹敏感性")
    for k in ("text_changed", "model_changed", "prefix_changed",
              "normalize_off", "reordered"):
        print(f"   {k:16s} 与基线不同={s[k] != s['baseline']}")
    print()
    v = r["verdict"]
    print(f"结论：{'通过' if v['pass'] else '未通过'}  {v}")

    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(r, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        print(f"\n已写入：{args.out}")
    return 0 if v["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
