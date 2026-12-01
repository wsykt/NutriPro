# -*- coding: utf-8 -*-
"""论断-证据绑定：生成候选 + 结构校验（docs/99 的 N3）。

为什么要分"生成"和"校验"两步
--------------------------
docs/99 N3 说得很清楚：**"来源存在、引用编号正确、片段包含词语都不等于支持结论"**。

所以这个工具**只做机器能判的部分**：

| 能判（本工具） | 不能判（留给人/模型） |
|---|---|
| 论断的 span 在当前正文里还切得出原文 | 这段文字是否真的支持这个结论 |
| 论断绑定的正文 hash 与当前正文一致 | 证据的人群/单位是否与论断匹配 |
| 论断里的 `[n]` 是否在来源范围内 | 证据片段是否被正确解读 |
| 每条证据有没有 quote、quote 够不够长 | quote 与 claim 的语义关系 |
| review 的状态与审核者类型是否合法 | 该不该给 supported |

**`supported` 永远由人/模型给，本工具只校验"有没有给、给得合不合法"。**

两个子命令
----------
    # 1) 从核对表 + 母稿生成候选绑定（span 用关键词近似定位，标 auto）
    python scripts/claim_bindings.py build \
        --table 03-核心论断与证据核对表.md --article 02-维生素D-....md \
        --out bindings-vd.json

    # 2) 校验（正文改了、offset 失效、引用越界、review 不合法都会报出来）
    python scripts/claim_bindings.py check \
        --bindings bindings-vd.json --article 02-维生素D-....md --out report.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

RE_TABLE_ROW = re.compile(r'^\|\s*([A-Z]+\d+)\s*\|(.+)\|\s*$')
RE_CITE = re.compile(r'\[(\d+)\]')
RE_MD_LINK = re.compile(r'\[([^\]]*)\]\(([^)]+)\)')

VALID_STATUS = {'supported', 'partial', 'insufficient', 'unreviewed'}
VALID_REVIEWER = {'ai_assisted', 'human_editor', 'professional'}


def sha256(text: str) -> str:
    return hashlib.sha256((text or '').encode('utf-8')).hexdigest()


def norm(s: str) -> str:
    return re.sub(r'\s+', '', s or '')


def parse_table(md: str) -> List[Dict[str, Any]]:
    """解析核对表：| ID | 论断 | 修改前 | 修改后 | 保留边界 | 来源 |"""
    out = []
    for line in md.splitlines():
        m = RE_TABLE_ROW.match(line.strip())
        if not m:
            continue
        cells = [c.strip() for c in m.group(2).split('|')]
        if len(cells) < 5:
            continue
        label, before, after, boundary, source = cells[0], cells[1], cells[2], cells[3], cells[4]
        link = RE_MD_LINK.search(source)
        out.append({
            'claim_id': m.group(1),
            'label': label,
            'status_before': before,
            'status_after': after,
            'boundary': boundary,
            'source_url': link.group(2) if link else source.strip(),
        })
    return out


def paragraphs(text: str) -> List[Tuple[int, int, str]]:
    """按空行切段，返回 (start, end, 段落原文)。"""
    out = []
    pos = 0
    for block in re.split(r'\n\s*\n', text):
        start = text.find(block, pos)
        if start < 0:
            start = pos
        end = start + len(block)
        if block.strip():
            out.append((start, end, block.strip()))
        pos = end
    return out


def _overlap_score(label: str, para: str) -> float:
    """label 的字符在段落里出现的比例（中文按字，不用分词）。"""
    chars = {c for c in norm(label) if '\u4e00' <= c <= '\u9fff'}
    if not chars:
        return 0.0
    hit = sum(1 for c in chars if c in para)
    return hit / len(chars)


def build(table_path: str, article_path: str) -> Dict[str, Any]:
    table = parse_table(Path(table_path).read_text(encoding='utf-8'))
    article = Path(article_path).read_text(encoding='utf-8')
    paras = paragraphs(article)
    a_hash = sha256(article)

    claims = []
    for row in table:
        # 近似定位：找与该论断 label 字面重叠最高的段落。
        # **这只是候选**，标 span_source=auto，必须人确认后才能当"已定位"。
        best = max(paras, key=lambda p: _overlap_score(row['label'], p[2]),
                   default=None)
        span = None
        if best is not None:
            span = {'start': best[0], 'end': best[1],
                    'text': best[2][:120],
                    'source': 'auto',
                    'note': '按 label 字面重叠近似定位，须人工确认'}
        claims.append({
            'claim_id': row['claim_id'],
            'label': row['label'],
            'span': span,
            'article_sha256': a_hash,
            'citations': sorted({int(x) for x in RE_CITE.findall(best[2] if best else '')}),
            'evidence': [{
                'source_id': f"src-{row['claim_id']}",
                'source_url': row['source_url'],
                'source_sha256': None,
                'locator': None,
                'quote': None,
                'population': None,
                'basis': None,
            }],
            'review': {
                'status': row['status_after'] if row['status_after'] in VALID_STATUS else 'unreviewed',
                'status_before': row['status_before'],
                'reviewer_type': 'ai_assisted',
                'boundary': row['boundary'],
                'professional_reviewed': False,
            },
        })

    return {
        'schema': 'claim-bindings-v1',
        'article_path': article_path,
        'article_sha256': a_hash,
        'table_path': table_path,
        'note': ('`span.source=auto` 是机器近似定位，必须人工确认；'
                 '`evidence.quote` 为空表示"还没摘原文片段"，不是"没有证据"。'
                 '`review.status` 来自核对表，未经专业审核。'),
        'claims': claims,
    }


def check(bindings: Dict[str, Any], article_path: str) -> Dict[str, Any]:
    article = Path(article_path).read_text(encoding='utf-8')
    a_hash = sha256(article)
    rows = []
    for c in bindings.get('claims') or []:
        issues: List[str] = []
        # 1) 正文版本
        if c.get('article_sha256') != a_hash:
            issues.append('stale_article: 论断绑定的正文版本与当前不一致，offset 已失效')
        # 2) span 能否切出原文
        span = c.get('span') or {}
        if span:
            s, e = span.get('start'), span.get('end')
            if not isinstance(s, int) or not isinstance(e, int) or not (0 <= s < e <= len(article)):
                issues.append('offset_invalid: span 越界')
            else:
                got = norm(article[s:e])
                want = norm(span.get('text') or '')
                if want and want not in got and got[:60] not in want:
                    issues.append('offset_mismatch: span 切出来的文本与记录不一致')
            if span.get('source') == 'auto':
                issues.append('span_unconfirmed: 定位是机器近似，须人工确认')
        else:
            issues.append('no_span: 没有文本范围')
        # 3) 引用编号 vs 来源数
        cites = c.get('citations') or []
        n_src = len(c.get('evidence') or [])
        if cites and n_src and max(cites) > n_src:
            # 核对表每行只记**一条**来源，而正文段落常常引用多个编号。
            # 这是"信息不足要补"，不是"绑定错误"，所以归 needs_review。
            issues.append(
                f'citation_out_of_range: 段落引用了 {["[" + str(x) + "]" for x in cites]}，'
                f'但只绑了 {n_src} 条来源（核对表每行只记一条，需补全）')
        # 4) 证据是否有 quote
        for ev in c.get('evidence') or []:
            if not ev.get('quote'):
                issues.append(f"evidence_no_quote: {ev.get('source_id')} 没有摘原文片段")
            elif len(norm(ev['quote'])) < 15:
                issues.append(f"evidence_quote_too_short: {ev.get('source_id')} 片段过短")
            if not ev.get('locator'):
                issues.append(f"evidence_no_locator: {ev.get('source_id')} 没有定位串")
        # 5) review 合法性
        rv = c.get('review') or {}
        if rv.get('status') not in VALID_STATUS:
            issues.append(f"review_status_invalid: {rv.get('status')}")
        if rv.get('reviewer_type') not in VALID_REVIEWER:
            issues.append(f"reviewer_type_invalid: {rv.get('reviewer_type')}")
        if rv.get('status') == 'supported' and rv.get('reviewer_type') == 'ai_assisted':
            issues.append('supported_by_ai_only: AI 辅助判为 supported，未经专业审核')

        # 只有"数据不合法/已失效"才阻断。
        # `span_unconfirmed` / `citation_out_of_range` / `evidence_no_quote` /
        # `evidence_no_locator` / `supported_by_ai_only` 都是**待补**，
        # 不是错误 —— 把待补判成阻断，等于让所有绑定一开始就红，没人会去看。
        hard = [i for i in issues if i.split(':')[0] in (
            'stale_article', 'offset_invalid', 'offset_mismatch',
            'review_status_invalid', 'reviewer_type_invalid')]
        rows.append({
            'claim_id': c.get('claim_id'), 'label': c.get('label'),
            'status': rv.get('status'), 'reviewer_type': rv.get('reviewer_type'),
            'issues': issues,
            'verdict': 'blocked' if hard else ('needs_review' if issues else 'ok'),
        })

    n = len(rows)
    return {
        'schema': 'claim-bindings-report-v1',
        'article_sha256': a_hash,
        'article_hash_matches': bindings.get('article_sha256') == a_hash,
        'n': n,
        'ok': sum(1 for r in rows if r['verdict'] == 'ok'),
        'needs_review': sum(1 for r in rows if r['verdict'] == 'needs_review'),
        'blocked': sum(1 for r in rows if r['verdict'] == 'blocked'),
        'caveat': ('本报告只判**结构**：版本、offset、引用越界、review 合法性。'
                   '**不判证据是否真的支持结论** —— 那需要人/模型，'
                   '`supported` 一律标 `professional_reviewed=false` 除非人明确改过。'),
        'rows': rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description='论断-证据绑定：生成候选 / 结构校验')
    sub = ap.add_subparsers(dest='cmd', required=True)

    b = sub.add_parser('build')
    b.add_argument('--table', required=True)
    b.add_argument('--article', required=True)
    b.add_argument('--out', required=True)

    c = sub.add_parser('check')
    c.add_argument('--bindings', required=True)
    c.add_argument('--article', required=True)
    c.add_argument('--out')

    args = ap.parse_args()

    if args.cmd == 'build':
        out = build(args.table, args.article)
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2),
                                  encoding='utf-8')
        print(f"生成 {len(out['claims'])} 条论断绑定 → {args.out}")
        print(f"  正文 hash {out['article_sha256'][:12]}…")
        auto = sum(1 for x in out['claims'] if (x.get('span') or {}).get('source') == 'auto')
        print(f"  span 自动定位 {auto}/{len(out['claims'])}（须人工确认）")
        return 0

    bindings = json.loads(Path(args.bindings).read_text(encoding='utf-8'))
    rep = check(bindings, args.article)
    if args.out:
        Path(args.out).write_text(json.dumps(rep, ensure_ascii=False, indent=2),
                                  encoding='utf-8')
    print(f"论断 {rep['n']}：ok {rep['ok']} / needs_review {rep['needs_review']} / blocked {rep['blocked']}")
    print(f"  正文 hash 一致：{rep['article_hash_matches']}")
    for r in rep['rows']:
        if r['issues']:
            print(f"  [{r['verdict']}] {r['claim_id']} {r['label'][:14]}: {r['issues'][0]}")
    if args.out:
        print(f'已写入：{args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
