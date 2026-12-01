# -*- coding: utf-8 -*-
"""生成知识库 **release manifest**（docs/99 的 N4）。

为什么不能拿 freeze 清单当 release
--------------------------------
`freeze_manifest.py` 回答的是"这轮结论依赖哪些文件的哪个版本"，
它记的是 **hash**；release 要回答的是"**要发布什么、能不能发布**"，
还需要：用途、人群、审核覆盖、切分/embedding 版本、索引集合、ID 策略。

更关键的是 docs/99 N4 的三条硬约束，freeze 清单里没有：

1. **`pending` 不因索引建成而变成 `approved`** —— 所以审核状态必须逐项记，
   不能用一个总数糊过去。
2. **`source_id` / `chunk_id` / 评测 `alias` 分别管理** —— 三者混用就会出现
   "改了 ID 伪造命中"（docs/98 已经踩过：切分改粒度，题库 gold 全断）。
3. **粒度不一致用明确映射，不批量改 ID** —— 所以 `id_policy` 要写清楚
   "题库按行/章节，索引按分类块，靠什么对应"，而不是悄悄改 ID。

这个脚本**只产出清单，不写任何集合、不改任何库**。`status` 默认 `shadow`。

用法
----
    python scripts/build_kb_release.py \
        --md-dir <迁移包/md> --fragments <影子片段.json> --audit <片段审核.json> \
        --chunks <chunks-new.json> --collection kb_v5 \
        --out release-shadow-20261031.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# md 目录前缀 → 用途。这是迁移包自己的分类，不是我们新造的。
PURPOSE_BY_PREFIX = {
    '00_说明': '说明',
    '01_基础标准': '基础标准（膳食指南/营养标准/食物成分/术语）',
    '02_人群营养': '人群营养建议',
    '03_科普文章': '科普文章（带出处）',
    '04_问答模板': '问答模板',
}
RE_POP = re.compile(r'(婴幼儿|儿童青少年|儿童|青少年|成人|孕妇|乳母|老年)')


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(p: Path) -> str:
    return sha256_bytes(p.read_bytes())


def purpose_of(rel_path: str) -> str:
    head = rel_path.split('/', 1)[0]
    return PURPOSE_BY_PREFIX.get(head, '未分类')


def population_of(name: str) -> Optional[str]:
    m = RE_POP.search(name)
    return m.group(1) if m else None


def main() -> int:
    ap = argparse.ArgumentParser(description='生成知识库 release manifest（不写库）')
    ap.add_argument('--md-dir', required=True)
    ap.add_argument('--fragments', required=True)
    ap.add_argument('--audit', required=True)
    ap.add_argument('--chunks', required=True)
    ap.add_argument('--collection', default='kb_v5')
    ap.add_argument('--status', default='shadow',
                    choices=['shadow', 'candidate', 'active', 'retired'])
    ap.add_argument('--out', required=True)
    args = ap.parse_args()

    md_dir = Path(args.md_dir)
    md_files = sorted(md_dir.glob('*.md'))

    # ---- 1) 语料 ----
    corpus_agg = hashlib.sha256()
    sources: List[Dict[str, Any]] = []
    for p in md_files:
        h = sha256_file(p)
        corpus_agg.update(f'{p.name}:{h}'.encode('utf-8'))
        sources.append({
            'source_id': f'src-{sha256_bytes(p.name.encode())[:12]}',
            'name': p.name,
            'sha256': h,
            'bytes': p.stat().st_size,
            'purpose': purpose_of(p.name),
            'population': population_of(p.name),
            # **审核状态逐项记，不从索引推断**。这里是"这份源有没有进过审核"，
            # 不是"它里面每一条都 approved"。
            'review_status': 'not_reviewed_at_source_level',
        })

    # ---- 2) 片段与审核 ----
    frag_path = Path(args.fragments)
    frag = json.loads(frag_path.read_text(encoding='utf-8'))
    frag_rows = [f for f in (frag.get('fragments') or [])
                 if f.get('kind') == 'table_row']

    audit_path = Path(args.audit)
    audit = json.loads(audit_path.read_text(encoding='utf-8'))
    audit_summary = audit.get('summary') or {}
    audit_rows = audit.get('rows') or []
    audit_fail = sum(1 for r in audit_rows if not r.get('ok_all7', r.get('ok')))

    # ---- 3) 切分 ----
    chunk_path = Path(args.chunks)
    chunks = json.loads(chunk_path.read_text(encoding='utf-8'))
    chunk_list = chunks['chunks'] if isinstance(chunks, dict) else chunks
    chunk_sha = sha256_bytes(
        '\n'.join(c.get('id', '') for c in chunk_list).encode('utf-8'))

    # ---- 3.5) PDF 源（表格片段来自这里，不是 md） ----
    pdf_names = sorted({f.get('source_file') for f in frag_rows if f.get('source_file')})
    pdf_sources = [{
        'source_id': f'src-pdf-{sha256_bytes(n.encode())[:12]}',
        'name': n,
        'purpose': '官方原件（表格片段来源）',
        'population': population_of(n),
        'review_status': 'table_rows_audited' if audit_fail == 0 else 'has_failures',
    } for n in pdf_names]

    # ---- 4) 组装 ----
    now = datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')
    body = {
        'schema': 'kb-release-v1',
        'status': args.status,
        'created_at': now,
        'corpus': {
            'md_count': len(md_files),
            'aggregate_sha256': corpus_agg.hexdigest(),
            'by_purpose': {},
        },
        'sources': sources,
        # **语料有两套源**：md（迁移包，喂切分）和 PDF（官方原件，喂表格片段）。
        # 同一个内容的两个载体，目前**没有绑定关系** —— 撤了 md，PDF 片段还在；
        # 撤了 PDF，md chunk 还在。这是 release 设计的真问题，不在这里假装解决。
        'pdf_sources': pdf_sources,
        'md_pdf_mapping': {
            'status': 'not_built',
            'note': ('md 与 PDF 是两套命名（`食养指南 成人肥胖（2024年版）.md` vs '
                     '`成人肥胖食养指南（2024年版）.pdf`），需要人工确认映射后才能联动撤回。'
                     '**不做模糊匹配自动建映射** —— 那是猜。'),
        },
        'fragments': {
            'path': frag_path.name,
            'sha256': sha256_file(frag_path),
            'table_rows': len(frag_rows),
            'audit': {
                'path': audit_path.name,
                'sha256': sha256_file(audit_path),
                'checks': 7,
                'rows': audit_summary.get('rows'),
                'ok_all7': audit_summary.get('ok_all7'),
                'failed': audit_fail,
                # 有失败行就不允许 candidate 以上
                'verdict': 'pass' if audit_fail == 0 else 'has_failures',
            },
        },
        'chunking': {
            'path': chunk_path.name,
            'chunk_count': len(chunk_list),
            'id_sha256': chunk_sha,
            'note': 'chunk_id = 相对路径#anchor；切分改变会让 anchor 变，题库 gold 随之失效',
        },
        'embedding': {
            'collection': args.collection,
            # **只记配置，不声称已灌库**。当前生产集合不含本 release 的 chunk。
            'indexed': False,
            'note': ('本 manifest 是清单，不代表已写入索引。'
                     '写入与否要看 Chroma 里该集合的实际条数与 id 指纹。'),
        },
        'id_policy': {
            'chunk_id': '相对路径#anchor',
            'source_id': '独立命名空间（src-<hash>），不复用 chunk_id',
            'eval_alias': '单独管理，不写进 chunk_id',
            'granularity': ('题库 gold 指向"行/章节"，索引按"分类块"切；'
                            '两者用显式映射（anchor 前缀 / 关键词）对应，'
                            '**不批量改 ID 制造命中**'),
        },
        'review_scope': {
            'table_rows_checked': audit_summary.get('rows'),
            'table_rows_passed': audit_summary.get('ok_all7'),
            'pending_items': 0 if audit_fail == 0 else audit_fail,
            'caveat': ('片段审核通过 ≠ 内容 approved。'
                       '`kb_staging` 里 3172 条 draft 不因本 release 建立而变成 approved。'),
        },
    }

    for s in sources:
        key = s['purpose']
        body['corpus']['by_purpose'][key] = body['corpus']['by_purpose'].get(key, 0) + 1

    # ---- 5) 指纹（不含 status/created_at，便于同内容不同状态比较） ----
    fp_src = dict(body)
    fp_src.pop('status', None)
    fp_src.pop('created_at', None)
    body['fingerprint'] = sha256_bytes(
        json.dumps(fp_src, ensure_ascii=False, sort_keys=True).encode('utf-8'))
    body['release_id'] = f"rel-{now[:10].replace('-', '')}-{body['fingerprint'][:8]}"

    Path(args.out).write_text(json.dumps(body, ensure_ascii=False, indent=2),
                              encoding='utf-8')

    print(f"release_id: {body['release_id']}  status: {body['status']}")
    print(f"  源 {len(sources)} 份 / 聚合 {body['corpus']['aggregate_sha256'][:12]}…")
    print(f"  片段 {len(frag_rows)} 行；审核 {audit_summary.get('rows')} 行，"
          f"通过 {audit_summary.get('ok_all7')}，失败 {audit_fail}")
    print(f"  切分 {len(chunk_list)} chunk（id 指纹 {chunk_sha[:12]}…）")
    print(f"  集合 {args.collection}（indexed=False，仅清单）")
    print(f"  指纹 {body['fingerprint'][:16]}…")
    print(f'已写入：{args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
