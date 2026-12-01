# -*- coding: utf-8 -*-
"""撤回一个来源：**追加事件**，不删任何东西（docs/99 的 N4）。

为什么是"追加"不是"删除"
--------------------
docs/99 N4 原话：「撤回用追加事件维护反向依赖，标记受影响候选/文章，**原历史记录保留**」。

删掉一条源会让"为什么之前答了那个"变成无据可查。追加事件则保留完整历史：
哪一天、因为什么、撤了哪份源、影响了哪些 chunk 和片段。

反向依赖怎么算
--------------
| 从 | 到 | 依据 |
|---|---|---|
| source | chunk | `chunk_id` 的前缀就是文件名（`<name>#<anchor>`） |
| source | 片段 | 片段的 `source_file` 字段 |
| source | 候选/文章 | 候选的 `generationContext` 里若有该 source 的引用（本工具只列待查，不判定） |

**只列受影响项，不自动改它们的审核状态** —— 撤回一份源不等于所有引用它的
论断都失效，那需要人重新审。工具给清单，人做决定。

用法
----
    # 撤回（追加事件）
    python scripts/retract_source.py --release release-shadow.json \
        --events retract-events.jsonl --source-name "食养指南 成人肥胖（2024年版）.md" \
        --reason "发现 2024 版已被 2026 版替代"

    # 只看影响面，不写事件
    python scripts/retract_source.py --release release-shadow.json \
        --source-name "..." --dry-run
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def load_json(p: str) -> Any:
    return json.loads(Path(p).read_text(encoding='utf-8'))


def find_source(release: Dict[str, Any], source_id: str, name: str) -> Dict[str, Any]:
    # 两套源都要查：md（喂切分）和 PDF（喂表格片段）。
    pool = (release.get('sources') or []) + (release.get('pdf_sources') or [])
    for s in pool:
        if source_id and s.get('source_id') == source_id:
            return s
        if name and s.get('name') == name:
            return s
    raise SystemExit(f'找不到来源：{source_id or name}')


def _basename(path: str) -> str:
    return (path or '').rsplit('/', 1)[-1]


def affected_chunks(chunks: List[Dict[str, Any]], name: str) -> List[str]:
    """按**文件名**匹配，不按前缀。

    两个口径不一致是实情：`release.sources[].name` 是磁盘上的扁平文件名
    （`食养指南 成人肥胖（2024年版）.md`），而 `chunk.id` 的前半段是
    **还原后的原始路径**（`02_人群营养/18_食养指南原文/食养指南 成人肥胖（2024年版）.md`）。
    直接 `startswith(name)` 会一个都匹配不上（实测 0 命中）。

    这正是 docs/99 说的"source_id / chunk_id / alias 分别管理" ——
    两者本来就是两套命名，只能靠 basename 桥接，不能靠改 ID 硬凑。
    """
    out = []
    for c in chunks:
        cid = str(c.get('id', ''))
        if _basename(cid.split('#', 1)[0]) == name:
            out.append(cid)
    return out


def affected_fragments(frag_rows: List[Dict[str, Any]], name: str) -> List[str]:
    return [f.get('locator') for f in frag_rows
            if _basename(str(f.get('source_file') or '')) == name and f.get('locator')]


def main() -> int:
    ap = argparse.ArgumentParser(description='撤回来源（追加事件，不删除）')
    ap.add_argument('--release', required=True)
    ap.add_argument('--events', default='retract-events.jsonl')
    ap.add_argument('--source-id', default='')
    ap.add_argument('--source-name', default='')
    ap.add_argument('--reason', default='')
    ap.add_argument('--chunks', default='', help='chunk 产物（算影响面用）')
    ap.add_argument('--fragments', default='', help='片段 JSON（算影响面用）')
    ap.add_argument('--mapping', default='',
                    help='md-pdf 映射 JSON（只认 status=confirmed 的条目）')
    ap.add_argument('--assume-confirmed', action='store_true',
                    help='**演示用**：把 auto_candidate 也当 confirmed。实际必须人确认。')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    release = load_json(args.release)
    src = find_source(release, args.source_id, args.source_name)

    chunk_hits: List[str] = []
    if args.chunks:
        chunks = load_json(args.chunks)
        chunk_list = chunks['chunks'] if isinstance(chunks, dict) else chunks
        chunk_hits = affected_chunks(chunk_list, src['name'])

    frag_hits: List[str] = []
    if args.fragments:
        frag = load_json(args.fragments)
        frag_hits = affected_fragments(frag.get('fragments') or [], src['name'])

    # 联动：md 和 PDF 是两套源（docs/107 实测互不影响）。
    # 只有**人确认过**的映射才联动 —— `auto_candidate` 不联动，否则就是拿猜的当真的。
    linked: Dict[str, Any] = {'applied': False, 'reason': '', 'pdf': None,
                             'fragments': 0, 'sample': []}
    if args.mapping and args.fragments:
        mp = load_json(args.mapping)
        for r in mp.get('rows') or []:
            if r.get('md') != src['name']:
                continue
            confirmed = r.get('status') == 'confirmed'
            if not confirmed and not args.assume_confirmed:
                linked['reason'] = (f"映射状态是 {r.get('status')}，未确认 → 不联动"
                                    '（加 --assume-confirmed 可演示联动效果）')
                break
            if not confirmed and args.assume_confirmed:
                linked['reason'] = '**演示模式**：把 auto_candidate 当 confirmed'
            pdf_name = r.get('pdf_candidate')
            if not pdf_name:
                linked['reason'] = '映射里没有 PDF 候选'
                break
            frag = load_json(args.fragments)
            hits = affected_fragments(frag.get('fragments') or [], pdf_name)
            linked.update(applied=True, pdf=pdf_name,
                          fragments=len(hits), sample=hits[:3])
            break

    event = {
        'event': 'retract_source',
        'at': datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
        'release_id': release.get('release_id'),
        'release_fingerprint': release.get('fingerprint'),
        'source_id': src.get('source_id'),
        'source_name': src.get('name'),
        'source_sha256': src.get('sha256'),
        'reason': args.reason,
        'linked_pdf': linked,
        'affected': {
            'chunks': len(chunk_hits),
            'linked_fragments': linked['fragments'],
            'chunk_ids_sample': chunk_hits[:5],
            'fragments': len(frag_hits),
            'fragment_locators_sample': frag_hits[:5],
            'candidates': 'unknown',
            'candidates_note': ('候选表需要按 generationContext 里的引用逐个查，'
                                '本工具不自动判定"哪些论断因此失效"'),
        },
        'action': ('仅标记。**不删除** chunk/片段/候选，'
                   '不自动把相关审核改成失效；需人重新审后出新版本。'),
    }
    event['event_id'] = hashlib.sha256(
        json.dumps(event, ensure_ascii=False, sort_keys=True).encode('utf-8')
    ).hexdigest()[:16]

    print(f"撤回：{src['name']}（{src.get('source_id')}）")
    print(f"  受影响 chunk：{len(chunk_hits)}")
    if chunk_hits:
        for c in chunk_hits[:3]:
            print(f'    - {c[:76]}')
    print(f"  受影响片段：{len(frag_hits)}")
    if frag_hits:
        for f in frag_hits[:3]:
            print(f'    - {f}')
    if linked['applied']:
        print(f"  联动 PDF：{linked['pdf']} → 片段 {linked['fragments']} 条"
              f"（{linked['reason']}）")
    elif linked['reason']:
        print(f"  未联动：{linked['reason']}")
    print(f"  候选/文章：需按引用逐个查（工具不自动判定）")

    if args.dry_run:
        print('  [dry-run] 未写事件')
        return 0

    p = Path(args.events)
    with p.open('a', encoding='utf-8') as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + '\n')
    print(f"  事件已追加：{p}（event_id {event['event_id']}）")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
