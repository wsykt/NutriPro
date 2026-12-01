# -*- coding: utf-8 -*-
"""生成 md ↔ PDF 的**候选映射**（docs/99 N4 的 B 项）。

为什么要这张表
--------------
docs/107 实测：撤 `食养指南 成人肥胖（2024年版）.md` 影响 215 个 chunk、
0 条片段；撤 `成人肥胖食养指南（2024年版）.pdf` 影响 0 个 chunk、673 条片段。
**同一份内容的两个载体互不联动，撤回等于没生效。**

要联动，就得知道"哪个 md 对应哪个 PDF"。

为什么只给候选、不自动建映射
--------------------------
两套命名不一样：

```
md   ：食养指南 成人肥胖（2024年版）.md
磁盘PDF：成人肥胖食养指南（2024年版）.pdf
mapping key：食养指南 成人肥胖（2024年版）.pdf   ← 第三种写法
```

模糊匹配能对上大多数，但**对不上时不能猜**。所以每条都标 `status`：

| status | 含义 |
|---|---|
| `auto_candidate` | 机器匹配，**必须人确认** |
| `confirmed` | 人确认过（本工具不写这个值） |
| `no_candidate` | 匹配不到，要人指 |

工具**只产出 `auto_candidate` 和 `no_candidate`**，`confirmed` 只能人填。

用法
----
    python scripts/build_md_pdf_mapping.py --md-dir <md> --pdf-dir <官方原件> \
        --out md-pdf-mapping.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 通用词：比对核心内容时去掉，否则"食养指南"会让所有指南互相像
STOPWORDS = ['食养指南', '指南', '规范', '标准', '报告', '年版', '版',
             '预包装食品', '技术要求', '技术规范', '使用指南', '知识库']
RE_YEAR = re.compile(r'[（(]?\d{4}\s*年?版?[）)]?')
RE_CODE = re.compile(r'(TCNSS|GB|WS|T/CNSS)\s*[/\s]*(\d{2,4})[\s-]*(\d{4})?', re.I)
RE_NOISE = re.compile(r'[（(][^）)]*[）)]|\s+')


def core(text: str) -> str:
    """去掉扩展名、年份、括号、通用词，只留核心内容词。"""
    s = re.sub(r'\.(md|pdf)$', '', text, flags=re.I)
    s = RE_CODE.sub('', s)
    s = RE_YEAR.sub('', s)
    s = RE_NOISE.sub('', s)
    for w in STOPWORDS:
        s = s.replace(w, '')
    return s.strip()


def code_of(text: str) -> str:
    m = RE_CODE.search(text)
    if not m:
        return ''
    return f'{m.group(1).upper()}{m.group(2)}'


def score(md: str, pdf: str) -> Tuple[float, List[str]]:
    """核心词字面重叠 + 编号一致。返回 (0~1, 理由)。"""
    why: List[str] = []
    s = 0.0
    cm, cp = core(md), core(pdf)
    if cm and cp:
        # 双向包含：`成人肥胖` ⊂ `成人肥胖` / 一方是另一方子串
        if cm == cp:
            s += 0.6
            why.append('核心词完全相同')
        elif cm in cp or cp in cm:
            s += 0.4
            why.append(f'核心词包含（{cm} ↔ {cp}）')
        else:
            overlap = len(set(cm) & set(cp)) / max(1, len(set(cm) | set(cp)))
            if overlap >= 0.5:
                s += 0.3 * overlap
                why.append(f'字符重叠 {overlap:.0%}')
    km, kp = code_of(md), code_of(pdf)
    if km and kp:
        if km == kp:
            s += 0.4
            why.append(f'标准编号一致（{km}）')
        else:
            why.append(f'编号不同（{km} vs {kp}）')
    return min(1.0, s), why


def main() -> int:
    ap = argparse.ArgumentParser(description='md ↔ PDF 候选映射（须人确认）')
    ap.add_argument('--md-dir', required=True)
    ap.add_argument('--pdf-dir', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--threshold', type=float, default=0.4)
    args = ap.parse_args()

    md_dir, pdf_dir = Path(args.md_dir), Path(args.pdf_dir)
    mds = sorted(p.name for p in md_dir.glob('*.md'))
    pdfs = sorted(p.name for p in pdf_dir.glob('*.pdf'))
    if not mds or not pdfs:
        print(f'md {len(mds)} 份 / pdf {len(pdfs)} 份 —— 有一边是空的',
              file=sys.stderr)
        return 2

    rows: List[Dict[str, Any]] = []
    for md in mds:
        scored = [(score(md, pdf), pdf) for pdf in pdfs]
        scored.sort(key=lambda x: -x[0][0])
        (best_s, why), best_pdf = scored[0] if scored else ((0.0, []), '')
        if best_s < args.threshold:
            rows.append({
                'md': md, 'pdf_candidate': None, 'score': round(best_s, 3),
                'why': why, 'status': 'no_candidate',
                'note': '匹配不到，需要人指定',
            })
            continue
        # 第二名的分数差太小 → 说明有歧义，标出来
        second = scored[1][0][0] if len(scored) > 1 else 0.0
        ambiguous = (best_s - second) < 0.15
        rows.append({
            'md': md, 'pdf_candidate': best_pdf, 'score': round(best_s, 3),
            'runner_up': scored[1][1] if len(scored) > 1 else None,
            'runner_up_score': round(second, 3),
            'why': why,
            'status': 'auto_candidate',
            'ambiguous': ambiguous,
            'note': ('两个候选分数接近，人工要仔细看' if ambiguous
                     else '机器匹配，须人确认'),
        })

    n_cand = sum(1 for r in rows if r['status'] == 'auto_candidate')
    n_amb = sum(1 for r in rows if r.get('ambiguous'))
    n_none = sum(1 for r in rows if r['status'] == 'no_candidate')

    out = {
        'schema': 'md-pdf-mapping-v1',
        'md_count': len(mds),
        'pdf_count': len(pdfs),
        'auto_candidate': n_cand,
        'ambiguous': n_amb,
        'no_candidate': n_none,
        'note': ('**全部是候选**。`status` 只可能是 `auto_candidate` 或 `no_candidate`；'
                 '`confirmed` 只能由人填。撤回联动前必须全部确认过。'
                 '`ambiguous=true` 表示前两名分数接近，优先看这些。'),
        'rows': rows,
    }
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2),
                              encoding='utf-8')

    print(f'md {len(mds)} 份 / pdf {len(pdfs)} 份')
    print(f'  候选 {n_cand}（其中有歧义 {n_amb}）/ 匹配不到 {n_none}')
    for r in rows[:6]:
        tag = '?' if r.get('ambiguous') else '✓'
        print(f"  {tag} {r['md'][:34]:36s} → {str(r['pdf_candidate'])[:30]:32s} {r['score']}")
    print(f'已写入：{args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
