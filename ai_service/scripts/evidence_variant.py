#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""生成"新版本"证据包（用于验证旧引用不被自动替换，docs/176）。

为什么要单独一个脚本
--------------------
一开始我在 Node 里重算 `canonical_digest`，图表一能对上、图表二对不上：

    Python  json.dumps(46.0)  →  "46.0"
    JS      JSON.stringify(46) →  "46"      ← 46.0 解析后成了整数

浮点整数值在 JS 里会丢小数点，跨语言重算摘要**必然**在某些数据上漂移。
所以摘要算法只保留在 Python 一处，Node 侧不再重算。

用法：
    python ai_service/scripts/evidence_variant.py \
      --in test_results/s6-article-citation/chart-evidence.json \
      --out test_results/s6-page/evidence-v1.0.1.json --version 1.0.1
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from build_article_citation import canonical_digest  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="生成新版本证据包")
    parser.add_argument("--in", dest="src", required=True)
    parser.add_argument("--out", dest="dst", required=True)
    parser.add_argument("--version", default="1.0.1")
    parser.add_argument("--suffix", default="（{version} 修订）",
                        help="追加到最后一条图注的标记，用 {version} 占位")
    args = parser.parse_args()

    payload = json.loads(Path(args.src).read_text(encoding="utf-8"))
    original_digest = payload.get("evidenceDigest")

    # 自检：原包重算必须与自带摘要一致，否则说明这份证据包本身被改过
    recomputed = canonical_digest({k: v for k, v in payload.items() if k != "evidenceDigest"})
    if original_digest and recomputed != original_digest:
        raise SystemExit(f"原证据包摘要不自洽：{recomputed[:16]}… != {original_digest[:16]}…")

    payload["evidenceVersion"] = args.version
    caption = payload.get("caption") or {}
    if caption:
        last_key = sorted(caption)[-1]
        caption[last_key] = caption[last_key] + args.suffix.format(version=args.version)

    payload["evidenceDigest"] = canonical_digest(
        {k: v for k, v in payload.items() if k != "evidenceDigest"})

    Path(args.dst).parent.mkdir(parents=True, exist_ok=True)
    Path(args.dst).write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                              encoding="utf-8")
    print(f"已写入 {args.dst}")
    print(f"  原版本 {original_digest[:16] if original_digest else '?'}… → "
          f"新版本 {args.version} {payload['evidenceDigest'][:16]}…")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
