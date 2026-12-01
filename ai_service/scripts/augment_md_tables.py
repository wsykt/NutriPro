# -*- coding: utf-8 -*-
"""把 markdown 表格的**表头复制进每一行**，生成一份派生语料（不动原迁移包）。

为什么
------
实测主召回排不上表格类问题的原因不是"文件里没有表"，而是
md 表格的行里只有值、没有列名：

    423:| 乳酪 |  | 25 | 90 | 5.6 | 7.0 | 1.9 | 奶酪、干酪 |

表头（`质量/g`、`能量/kcal`）在上面单独几行，被切到另一个 chunk 里。
于是查询「乳酪 质量 g」匹配不上这一行 —— 检索层再调也救不回来。

片段层早就做了这件事（`header_path`），主召回没做。这个脚本把同一件事
补到 md 上，用来验证「表头进正文」值不值得做成上游改动。

输出
----
只写派生目录，**绝不改原迁移包**（它是冻结件，sha 已记进 freeze manifest）。

用法
----
    python scripts/augment_md_tables.py --src <md目录> --out <派生目录>
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

RE_SEP = re.compile(r'^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$')
# "像表头名"的单元格：带括号单位，或本身就是单位/短标签
RE_HEADERISH = re.compile(r'[（(][^）)]*[）)]|^(?:kcal|kJ|g|mg|%|mL)$')


def _cells(line: str) -> List[str]:
    s = line.strip()
    if s.startswith('|'):
        s = s[1:]
    if s.endswith('|'):
        s = s[:-1]
    return [c.strip() for c in s.split('|')]


def _clean(s: str) -> str:
    """去掉单元格里的换行标记和多余空白。"""
    return re.sub(r'\s+', ' ', s.replace('<br>', ' ')).strip()


def _col_names(header_rows: List[List[str]], width: int) -> List[str]:
    """多行表头按列纵向合并：`提供能量和营养成分 / 能量 (kcal)`。

    横向合并（colspan）的判据要分两种情况，混在一起会出错：

    | 上一行该列 | 本行该列 | 含义 | 处理 |
    |---|---|---|---|
    | 空 | 空 | 本行的格横跨到这里 | 继承本行左侧 |
    | 有值 | 空 | 本行没有子列名 | **不继承** |

    第二行如果无条件继承左侧，`食物举例` 会变成
    `食物举例 / 碳水化合物 (g)` —— 因为 413 行最后一格是空的，
    而它左边是 `碳水化合物 (g)`。
    """
    names: List[List[str]] = [[] for _ in range(width)]
    for k, row in enumerate(header_rows):
        carried = ''
        for i in range(width):
            v = _clean(row[i]) if i < len(row) else ''
            prev_has = bool(k > 0 and i < len(header_rows[k - 1])
                            and _clean(header_rows[k - 1][i]))
            if v:
                carried = v
                names[i].append(v)
            elif carried and not prev_has:
                names[i].append(carried)
    return [' / '.join(dict.fromkeys(n)) if n else '' for n in names]


def convert_block_legend(block: List[str]) -> Tuple[List[str], int]:
    """在表格**前面加一行列名对照**，表格本身原样保留。

    为什么不是每行内联列名：实测每行重复 6 次表头名会把该节的词频结构打散，
    T7 chunk 命中 18.5%→16.7%、表格题文件命中 67.7%→58.1%。
    而 BM25 是 chunk 级的 —— 只要"列名"和"值"落在同一个 chunk 里就够了，
    不需要每行都带。
    """
    sep = None
    for i, ln in enumerate(block):
        if RE_SEP.match(ln):
            sep = i
            break
    if sep is None or sep == 0:
        return block, 0
    header_rows = [_cells(ln) for ln in block[:sep]]
    width = max(len(r) for r in header_rows)
    cols = [_clean(c) for c in _col_names(header_rows, width)]
    cols = [c for c in cols if c]
    if not cols:
        return block, 0
    legend = '- 本表列名：' + '｜'.join(cols)
    return [legend] + block, len(block) - sep - 1


def convert_block(block: List[str]) -> Tuple[List[str], int]:
    """把一个表格块转成带列名的列表行。返回 (新行, 数据行数)。"""
    sep = None
    for i, ln in enumerate(block):
        if RE_SEP.match(ln):
            sep = i
            break
    if sep is None or sep == 0:
        return block, 0

    header_rows = [_cells(ln) for ln in block[:sep]]

    # **表头的第二行常常在分隔线之后。**
    #
    # 实测该表在 md 里长这样：
    #     411 | 食物种类 |  | 质量 (g) | 提供能量和营养成分 |  |  |  | 食物举例 |
    #     412 | --- | --- | --- | --- | --- | --- | --- | --- |
    #     413 |  |  |  | 能量 (kcal) | 蛋白质 (g) | 脂肪 (g) | 碳水化合物 (g) |  |
    # 413 是表头（子列名），不是数据。不识别的话它会被当成一行数据，
    # 而 414 起的真实数据会继承"提供能量和营养成分"这个上层名当列名 ——
    # 得到 `提供能量和营养成分 90` 这种既不是列名也不是值的东西。
    data_start = sep + 1
    extra = 0
    while data_start < len(block) and extra < 2:
        cells = _cells(block[data_start])
        first = _clean(cells[0]) if cells else ''
        if first:
            break
        if not any(RE_HEADERISH.search(_clean(c)) for c in cells[1:]):
            break
        header_rows.append(cells)
        data_start += 1
        extra += 1
    width = max(len(r) for r in header_rows)
    for r in header_rows:
        width = max(width, len(r))
    for ln in block[data_start:]:
        width = max(width, len(_cells(ln)))
    cols = _col_names(header_rows, width)

    out: List[str] = []
    n_data = 0
    last_label = ''
    for ln in block[data_start:]:
        cells = [_clean(c) for c in _cells(ln)]
        cells += [''] * (width - len(cells))
        label = cells[0] or last_label
        if cells[0]:
            last_label = cells[0]
        parts = []
        for i in range(1, width):
            v = cells[i]
            if not v or v in ('—', '-', '/'):
                continue
            name = cols[i]
            parts.append(f'{name} {v}' if name else v)
        if not label and not parts:
            continue
        body = '，'.join(parts)
        line = f'- {label}：{body}' if label and body else (f'- {label}' if label else f'- {body}')
        out.append(line)
        n_data += 1
    return out, n_data


def convert_text(text: str, mode: str = 'inline') -> Tuple[str, Dict[str, int]]:
    lines = text.split('\n')
    out: List[str] = []
    stats = {'tables': 0, 'data_rows': 0}
    i = 0
    while i < len(lines):
        if lines[i].lstrip().startswith('|'):
            j = i
            while j < len(lines) and lines[j].lstrip().startswith('|'):
                j += 1
            block = lines[i:j]
            new, n = (convert_block_legend(block) if mode == 'legend'
                      else convert_block(block))
            if n:
                stats['tables'] += 1
                stats['data_rows'] += n
                out.extend(new)
            else:
                out.extend(block)
            i = j
            continue
        out.append(lines[i])
        i += 1
    return '\n'.join(out), stats


def main() -> int:
    ap = argparse.ArgumentParser(description='表头复制进每一行（派生语料）')
    ap.add_argument('--src', required=True, help='原 md 目录')
    ap.add_argument('--out', required=True, help='派生目录（必须不存在或为空）')
    ap.add_argument('--report', help='可选：写出统计 json')
    ap.add_argument('--mode', default='inline', choices=['inline', 'legend'],
                    help='inline = 每行内联列名；legend = 表前加一行列名对照')
    args = ap.parse_args()

    src = Path(args.src)
    out = Path(args.out)
    if not src.is_dir():
        print(f'源目录不存在：{src}', file=sys.stderr)
        return 2
    if out.exists() and any(out.iterdir()):
        print(f'输出目录非空，拒绝覆盖：{out}', file=sys.stderr)
        return 2
    out.mkdir(parents=True, exist_ok=True)

    total: Dict[str, Any] = {'files': 0, 'tables': 0, 'data_rows': 0, 'per_file': {}}
    for f in sorted(src.rglob('*.md')):
        rel = f.relative_to(src)
        text = f.read_text(encoding='utf-8', errors='replace')
        new, stats = convert_text(text, mode=args.mode)
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(new, encoding='utf-8')
        total['files'] += 1
        total['tables'] += stats['tables']
        total['data_rows'] += stats['data_rows']
        if stats['tables']:
            total['per_file'][str(rel)] = stats

    # 非 md 文件原样复制（mapping.json 之类不在 md 目录，这里只兜底）
    for f in src.iterdir():
        if f.is_file() and f.suffix != '.md':
            shutil.copy2(f, out / f.name)

    print(f"文件 {total['files']}，表格 {total['tables']}，数据行 {total['data_rows']}")
    print(f'派生目录：{out}')
    if args.report:
        Path(args.report).write_text(
            json.dumps(total, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'统计：{args.report}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
