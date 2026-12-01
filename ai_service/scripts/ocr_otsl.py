# -*- coding: utf-8 -*-
"""把 Xiaomi-OCR-0 输出的 OTSL 表格解析成行，并与 PyMuPDF 的原文核对配对。

为什么需要这一步
----------------
模型输出的是 OTSL（`<fcel>` 单元格、`<nl>` 换行、`<ucel>` 合并），
不是 Markdown 表格 —— 官方说明 OTSL 需转 HTML/Markdown 才是可读表格。
在转换之前先做**机器可比的核对**，比人眼看输出可靠：

对每一行「标签 + 数值」，检查这两个串在 PDF 原始文字里是否**相邻出现**
（允许中间隔着别的单元格文本，但不允许跨行太远）。
PyMuPDF 在 p70 上把 19 个活动名并进一格、19 个 MET 并进另一格 ——
所以它的"配对"是丢的；如果模型的行里两者在原文中确实相邻，
说明模型恢复的是真实版式，不是编的。

局限：这是**版式相邻性**检查，不是语义正确性检查。
标签和数值在原文相邻，也可能是模型把两行拼成一行。要判语义得人看。

用法
----
    python scripts/ocr_otsl.py --json <probe.json> --pdf <原件> --page 70
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pymupdf
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from kb_forge.ocr_blocks import parse_document

TAG = re.compile(r'<(/?)(fcel|ecel|lcel|ucel|xcel|ched|rhed|srow|nl)>')


def parse_otsl(text: str) -> List[List[str]]:
    """把 OTSL 串解析成二维表。

    OTSL 语义（按官方格式）：
      `<fcel>` 带内容的新单元格；`<ecel>` 空单元格；`<lcel>` 向左合并；
      `<ucel>` 向上合并；`<nl>` 换行。
    合并标记本身不产生新文本，但要占位，否则列会错位。
    """
    # Compatibility view only. Use parse_document() to retain table boundaries.
    return [row for block in parse_document(text)['blocks']
            if block['kind'] == 'table' for row in block['rows']]


# 标点归一：模型输出用 ASCII 冒号/括号，PDF 原文多用全角。
# 不归一的话 `广播体操:第九套` 会被判成"标签不在原文" —— 是比对器的问题，
# 不是模型的问题（实测 16 条"标签缺失"里绝大多数是这个原因）。
_PUNCT = str.maketrans({'：': ':', '，': ',', '（': '(', '）': ')',
                        '；': ';', '、': ',', '－': '-', '—': '-',
                        '～': '~', '％': '%',
                        # 比较符：原文用全角，模型输出 ASCII。
                        # 漏了这三个，`24.0≤BMI＜28.0` 会被判成"数值不在原文"，
                        # 白白记成 4 处"编造"（p68 实测）。
                        '＜': '<', '＞': '>', '＝': '=',
                        '≦': '≤', '≧': '≥'})


def _cmp(s: str) -> str:
    return re.sub(r'\s+', '', (s or '').translate(_PUNCT))


def _value_present(value: str, text: str) -> bool:
    return bool(value and re.search(r'(?<![\d.A-Za-z])' + re.escape(value)
                                   + r'(?![\d.A-Za-z])', text))


def page_text(pdf: Path, page_no: int) -> str:
    doc = pymupdf.open(str(pdf))
    try:
        return _cmp(doc[page_no - 1].get_text())
    finally:
        doc.close()


def check_pairs(rows: List[List[str]], flat: str,
                max_gap: int = 40) -> Dict[str, Any]:
    """每行「标签 + 数值」在原文里是否相邻出现。

    @param max_gap 两者之间允许的最大字符数。表格一行内通常 <20 字。
    """
    checked = 0
    adjacent = 0
    missing = 0
    label_ok = 0
    value_ok = 0
    bad: List[Dict[str, Any]] = []
    fabricated: List[Dict[str, Any]] = []
    for r in rows:
        cells = [c for c in r if c]
        if len(cells) < 2:
            continue
        label, value = cells[0], cells[1]
        # 只要数值形态的配对（纯数字 / 范围 / 带单位）
        if not re.search(r'\d', value):
            continue
        checked += 1
        lab = _cmp(label)
        val = _cmp(value)
        li = flat.find(lab)
        # 编造检查：标签/数值在原文里到底有没有。
        # 三线表的 PDF 文字是**列序**（先所有标签再所有数值），
        # 所以"相邻"会失败，但"都存在"仍能证明不是编的 —— 两者要分开报。
        if li >= 0:
            label_ok += 1
        else:
            fabricated.append({'label': label[:20], 'reason': '标签不在原文'})
        if _value_present(val, flat):
            value_ok += 1
        elif val:
            fabricated.append({'label': label[:20], 'value': value[:16],
                               'reason': '数值不在原文'})
        if li < 0:
            missing += 1
            bad.append({'label': label[:20], 'reason': '标签不在原文'})
            continue
        # 在标签之后的 max_gap 字符内找数值。
        # **要遍历所有出现位置**：`肥胖` 在标题「成人肥胖判定标准」里也出现，
        # 只取第一处会永远错过表格里那一行（p68 实测 2 条假失败）。
        hits = [m.start() for m in re.finditer(re.escape(lab), flat)]
        ok = any(_value_present(val, flat[i + len(lab): i + len(lab) + max_gap])
                 for i in hits)
        if ok:
            adjacent += 1
        else:
            bad.append({'label': label[:20], 'value': value[:12],
                        'reason': '数值不紧邻标签'})
    return {
        'pairs_checked': checked,
        'adjacent': adjacent,
        'label_missing': missing,
        'not_adjacent': checked - adjacent - missing,
        'rate': round(adjacent / checked, 4) if checked else None,
        # 编造检查（与"相邻"独立）：标签/数值是否真的出现在原文
        'label_in_page': label_ok,
        'value_in_page': value_ok,
        'fabricated': len(fabricated),
        'examples_fabricated': fabricated[:5],
        'examples_bad': bad[:5],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description='OTSL 解析与配对核对')
    ap.add_argument('--json', required=True, help='xiaomi_ocr_probe 的输出')
    ap.add_argument('--pdf', required=True)
    ap.add_argument('--page', type=int, required=True)
    ap.add_argument('--max-gap', type=int, default=40)
    ap.add_argument('--out')
    args = ap.parse_args()

    probe = json.loads(Path(args.json).read_text(encoding='utf-8'))
    rows = parse_otsl(probe['text'])
    document = parse_document(probe['text'])
    flat = page_text(Path(args.pdf), args.page)
    res = check_pairs(rows, flat, args.max_gap)

    out = {
        'source_probe': args.json,
        'model': probe.get('model'),
        'pdf': args.pdf, 'page': args.page,
        'rows_parsed': len(rows),
        'tables': [b for b in document['blocks'] if b['kind'] == 'table'],
        'parse_errors': document['errors'],
        'activation_allowed': False,
        'row_samples': rows[:5],
        'pairing': res,
        'note': ('仅为文本序列邻近代理，非几何、结构或语义正确性证明；'
                 '未命中也可能是文字层缺失，不能直接判模型编造。'),
    }
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2),
                                  encoding='utf-8')

    print(f'解析出 {len(rows)} 行')
    for r in rows[:4]:
        print('  ', ' | '.join(c[:22] for c in r if c)[:110])
    p = res
    rate = '—' if p['rate'] is None else f"{p['rate']:.1%}"
    print(f"\n配对核对：{p['adjacent']}/{p['pairs_checked']} 相邻（{rate}）"
          f" | 标签在原文 {p['label_in_page']} 值在原文 {p['value_in_page']}"
          f" 疑似编造 {p['fabricated']}")
    for b in p['examples_fabricated']:
        print('   编造:', b)
    for b in p['examples_bad']:
        print('   反例:', b)
    if args.out:
        print(f'\n已写入：{args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
