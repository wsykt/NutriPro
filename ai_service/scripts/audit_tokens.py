# -*- coding: utf-8 -*-
"""真实 token 审计：确认实际编码输入有没有被截断。

为什么必须用真分词器
--------------------
前面切分粒度那轮用的是"字符数 ≤ 400"当代理，理由是"中文约 1 字 1 token"。
这个假设**没有验证过**。BGE 用的是 BERT 中文词表，实际是：
    汉字 ≈ 1 token
    数字/英文/符号 ≈ 0.5~1 token（`9450(2250)` 可能只有 6 token）
    `μgRE` 这类混合串可能被拆成更多
所以字符数和 token 数**不是线性关系**，必须实测。

审计对象
--------
| 对象 | 实际编码的字符串 |
|---|---|
| 知识库 chunk | `anchor + ' ' + text`（和 `ingest_kb_v5` 一致） |
| 表格片段 | `fragment['text']`（将来入索引时的文本） |

两项检查
--------
1. **超限率**：token 数 > 512（BGE 的 max_seq_length）的条数与占比
2. **截断字符占比**：被截掉的部分占总字符的比例 —— 直接反映"多少内容看不见"

用法
----
    python scripts/audit_tokens.py --md-dir <md> --fragments <json> --out token-audit.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.build_kb_chunks import build, load_mapping  # noqa: E402

MODEL_DIR = 'models/bge-base-zh-v1.5'
MAX_TOKENS = 512


def _tokenizer():
    from transformers import AutoTokenizer

    return AutoTokenizer.from_pretrained(MODEL_DIR, local_files_only=True)


def _stats(tok_lens: List[int], char_lens: List[int]) -> Dict[str, Any]:
    n = len(tok_lens) or 1
    over = [i for i, t in enumerate(tok_lens) if t > MAX_TOKENS]
    # 被截掉的字符：按"token 比例"折算成字符数（线性近似，只用于估算）
    lost = 0
    for t, c in zip(tok_lens, char_lens):
        if t > MAX_TOKENS:
            lost += c * (1 - MAX_TOKENS / t)
    return {
        'count': len(tok_lens),
        'tokens_median': statistics.median(tok_lens),
        'tokens_p90': sorted(tok_lens)[int(len(tok_lens) * 0.9)],
        'tokens_p99': sorted(tok_lens)[int(len(tok_lens) * 0.99)],
        'tokens_max': max(tok_lens),
        'over_512': len(over),
        'over_512_rate': round(len(over) / n, 4),
        'chars_median': statistics.median(char_lens),
        'chars_max': max(char_lens),
        # 字符/token 比值 —— 用来验证"1 字 1 token"这个假设成不成立
        'chars_per_token': round(sum(char_lens) / max(1, sum(tok_lens)), 3),
        'truncated_chars_ratio': round(lost / max(1, sum(char_lens)), 4),
    }


def audit(md_dir: Optional[str], mapping: Optional[str],
          fragments: Optional[str]) -> Dict[str, Any]:
    tk = _tokenizer()
    out: Dict[str, Any] = {'model': MODEL_DIR, 'max_tokens': MAX_TOKENS}

    if md_dir:
        chunks = build(md_dir, load_mapping(mapping))
        texts = [f'{c.anchor} {c.text}' for c in chunks]
        enc = tk(texts, add_special_tokens=True, truncation=False)
        tok_lens = [len(x) for x in enc['input_ids']]
        char_lens = [len(t) for t in texts]
        out['chunks'] = {**_stats(tok_lens, char_lens),
                         'text_template': 'anchor + " " + text'}
        # 找最长的几条，便于人看
        order = sorted(range(len(tok_lens)), key=lambda i: -tok_lens[i])[:5]
        out['chunks']['longest'] = [
            {'id': chunks[i].id, 'tokens': tok_lens[i],
             'chars': char_lens[i], 'kind': chunks[i].kind} for i in order]

    if fragments:
        data = json.loads(Path(fragments).read_text(encoding='utf-8'))
        frags = data.get('fragments') or []
        texts = [f['text'] for f in frags]
        if texts:
            enc = tk(texts, add_special_tokens=True, truncation=False)
            tok_lens = [len(x) for x in enc['input_ids']]
            char_lens = [len(t) for t in texts]
            out['fragments'] = {**_stats(tok_lens, char_lens),
                                'text_template': 'fragment.text'}
            order = sorted(range(len(tok_lens)), key=lambda i: -tok_lens[i])[:5]
            out['fragments']['longest'] = [
                {'locator': frags[i].get('locator'), 'tokens': tok_lens[i],
                 'chars': char_lens[i], 'text': texts[i][:60]} for i in order]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description='真实 token 审计')
    ap.add_argument('--md-dir')
    ap.add_argument('--mapping')
    ap.add_argument('--fragments')
    ap.add_argument('--out')
    args = ap.parse_args()

    r = audit(args.md_dir, args.mapping, args.fragments)

    for key, label in (('chunks', '知识库 chunk'), ('fragments', '表格片段')):
        s = r.get(key)
        if not s:
            continue
        print(f"[{label}] {s['count']} 条（编码输入：{s['text_template']}）")
        print(f"  token 中位数 {s['tokens_median']:.0f} / p90 {s['tokens_p90']} / "
              f"p99 {s['tokens_p99']} / 最大 {s['tokens_max']}")
        print(f"  超过 {MAX_TOKENS} token：{s['over_512']} 条（{s['over_512_rate']:.1%}）")
        print(f"  字符/token 比：{s['chars_per_token']}（1.0 才说明'1 字 1 token'成立）")
        print(f"  截断字符占比：{s['truncated_chars_ratio']:.1%}")
        for x in s['longest']:
            tag = x.get('id') or x.get('locator')
            print(f"    最长：{x['tokens']} token / {x['chars']} 字  {tag}")
        print()

    if args.out:
        p = Path(args.out)
        if p.exists():
            print(f"已存在，拒绝覆盖：{p}", file=sys.stderr)
            return 2
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f"已写入：{p}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
