# -*- coding: utf-8 -*-
"""导出**计量基准待核定清单**：每张表一条，标出"能不能从原文直接确定"。

为什么需要这份清单
------------------
`250（g）` 是"每份 250g"还是"每 100g 250g"，是两个完全不同的答案。
实测语料里 111 张表，只有一小部分在标题里写了 `（/份）`，
其余靠脚注、表头比值，或者**根本没写**。

`table_channel._resolve_basis()` 只能从原文抽，抽不到就标 `unresolved` ——
这是对的（不猜），但**清单要有人看**：哪几张表真的没声明，需要人工核定或回原文补。

三种状态
--------
| 状态 | 含义 | 谁处理 |
|---|---|---|
| `resolved_by_title` | 表标题里就写了（`（/份）`、`（kg/m`） | 自动，可信 |
| `need_review` | 标题没写，但表头/脚注可能有 → 要逐表看 | 人 |
| `no_title_found` | md 里没找到表标题行 | 人（可能表标题被切碎） |

用法
----
    python scripts/export_basis_queue.py --md-dir <迁移包/md> \
        --out 基准待核定-20261031.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kb_forge.table_channel import _resolve_basis  # noqa: E402

# md 里的表标题是**纯文本行**（不是 `##` 标题）：
#   `表2.1 谷薯杂豆类食物交换表（/份）`
#   `表5.4 6～17岁儿童青少年性别年龄别BMI筛查超重与肥胖界值(kg/m²)`
RE_TABLE_TITLE = re.compile(r'^\s*(表\s*[0-9A-Z]+(?:\.[0-9]+)?\s*[^\n]{2,60})$',
                            re.M)
# 明显的非表标题（"表2.1～2.6 根据……列举了"这种正文引用）
RE_PROSE = re.compile(r'(列举|根据|如下|见|所示|参见|～\s*\d+\.\d+\s*)')


def scan_md(md_dir: Path) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for p in sorted(md_dir.glob('*.md')):
        try:
            text = p.read_text(encoding='utf-8')
        except Exception:
            continue
        for m in RE_TABLE_TITLE.finditer(text):
            title = re.sub(r'\s+', ' ', m.group(1)).strip()
            if RE_PROSE.search(title):
                continue
            out.append({'file': p.name, 'title': title,
                        'line': text[:m.start()].count('\n') + 1})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description='导出计量基准待核定清单')
    ap.add_argument('--md-dir', required=True)
    ap.add_argument('--out', required=True)
    args = ap.parse_args()

    md_dir = Path(args.md_dir)
    if not md_dir.is_dir():
        print(f'md 目录不存在：{md_dir}', file=sys.stderr)
        return 2

    titles = scan_md(md_dir)
    # 同一份文件里重复出现的同一标题只留一次（目录/正文各一次）
    seen = set()
    items: List[Dict[str, Any]] = []
    for t in titles:
        key = (t['file'], t['title'])
        if key in seen:
            continue
        seen.add(key)
        basis, src = _resolve_basis(t['title'], [], {'values': []})
        if src == 'table_title':
            status = 'resolved_by_title'
        else:
            status = 'need_review'
        items.append({
            'file': t['file'], 'title': t['title'], 'line': t['line'],
            'basis_from_title': basis or None,
            'status': status,
            # 人填这一项；空 = 还没核
            'human_basis': None,
            'human_note': '',
        })

    by_status: Dict[str, int] = {}
    for it in items:
        by_status[it['status']] = by_status.get(it['status'], 0) + 1

    out = {
        'schema': 'basis-queue-v1',
        'md_dir': str(md_dir),
        'count': len(items),
        'by_status': by_status,
        'note': ('标题里写了基准的自动标 resolved_by_title；其余 need_review，'
                 '须逐表看表头/脚注后填 human_basis。'
                 '**本清单不猜基准** —— 空着就是没核定。'),
        'items': items,
    }
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2),
                              encoding='utf-8')

    print(f'表标题 {len(items)} 条：{by_status}')
    for it in items[:8]:
        mark = '✓' if it['status'] == 'resolved_by_title' else '?'
        print(f"  {mark} [{it['file'][:18]}] {it['title'][:46]}"
              f"  {it['basis_from_title'] or ''}")
    print(f'已写入：{args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
