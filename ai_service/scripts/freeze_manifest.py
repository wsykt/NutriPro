# -*- coding: utf-8 -*-
"""冻结版本：把「原件 / 片段 / 模型 / 题库 / 映射 / 代码」的指纹写进一份清单。

为什么需要
----------
后面所有结论（审核通过率、token 截断率、评测分数）都只在**特定版本**下成立。
没有冻结清单，过两周就说不清"当时用的是哪份 PDF、哪个模型、哪版题库"。

清单自校验
----------
`manifest_id` = 清单正文（不含 id 自身）的 sha256。
`--verify` 重算一遍，任何一项变了就报出来 —— 包括"文件多了"和"文件少了"。

覆盖哪些
--------
| 类别 | 内容 |
|---|---|
| 原件 | 官方原件/*.pdf 的 sha256 |
| 语料 | 迁移包 md 逐文件 sha256 + 聚合 |
| 映射 | mapping.json |
| 题库 | t7_dataset_v5.json |
| 片段 | 影子片段 JSON（含审核报告） |
| 模型 | 配置哈希 + 权重 size/mtime（不哈希权重内容，见 vector_cache） |
| 代码 | 关键模块的 sha256（改了代码就该重新冻结） |

用法
----
    python scripts/freeze_manifest.py --out freeze-20261029.json
    python scripts/freeze_manifest.py --verify freeze-20261029.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kb_forge.vector_cache import model_descriptor  # noqa: E402

MANIFEST_VERSION = 'freeze-v1'

BASE = Path(r'C:\Users\13425\Desktop\个人健康助手')
# 迁移包在**桌面**，不在项目目录里 —— 别写成 BASE / '知识库迁移包-...'
MIGRATION = BASE.parent / '知识库迁移包-20261027'
OFFICIAL = BASE / '知识库工作包' / '01-原始资料' / '官方原件'
FRAG_DIR = BASE / '知识库工作包' / '01-原始资料'

AI = Path(__file__).resolve().parent.parent
MODEL_DIR = AI / 'models' / 'bge-base-zh-v1.5'

CODE_FILES = [
    'kb_forge/pdf_table_regions.py',
    'kb_forge/pdf_three_line.py',
    'kb_forge/table_autoregion.py',
    'kb_forge/shadow_fragments.py',
    'kb_forge/vector_cache.py',
    'kb_forge/chunk_retriever.py',
    # 复核 docs/80 §8 指出：这 6 个是评测链路的关键模块，
    # 之前不在清单里 —— 于是"旧 manifest 一致"根本代表不了最新评测链路。
    'kb_forge/table_channel.py',
    'kb_forge/evidence_ids.py',
    'eval/knowledge_gate.py',
    'scripts/build_kb_chunks.py',
    'scripts/audit_fragments_v2.py',
    'scripts/build_table_eval_set.py',
    'scripts/eval_table_set.py',
    'scripts/eval_v2.py',
    # 这两个也影响结果：一个产核图抽样与判定，一个产 PDF→MD 映射和锚点
    'scripts/stratified_review.py',
    'scripts/eval_three_arms.py',
    'scripts/analyze_routing.py',
    # 这一轮新增：一个做配对比较（差值 + bootstrap CI + McNemar），
    # 一个做来源选择的离线诊断。没有它们，"提升了 38 个点"就只是数字。
    'scripts/compare_runs.py',
    'scripts/diagnose_source_rank.py',
    # 这一轮新增：导出口径待核定清单（基准）
    'scripts/export_basis_queue.py',
    # 保留集构建 + 答案可推导性检验
    'scripts/build_keepset.py',
    'scripts/check_answer_derivable.py',
    # 跨模块诊断：id 对齐 + 两种口径的 Hit@5
    'scripts/diagnose_id_alignment.py',
    'scripts/eval_content_match.py',
]

# 评测输入：题集 + 审核结果。冻结时一起绑，否则"重跑结果可复现"无从谈起。
EVAL_INPUTS = [
    ('eval/datasets/t7-v5/t7_dataset_v5.json', 'T7 题库'),
    # v3 保留：历史数字（16.1%/38.7%）都建立在它上面，不能删。
    ('../../知识库工作包/01-原始资料/表格评测集-v3-20261031.json', '表格专项题集 v3'),
    ('../../知识库工作包/01-原始资料/表格评测集-v5-20261031.json', '表格专项题集 v5（挡多值串/泛标签）'),
    ('../../知识库工作包/01-原始资料/片段审核v2-20261031.json', '五维审核结果'),
    # v2 片段：修了分层表头匹配 + 加 evidence_fields。**旧片段保留**，
    # 55.9% 那个快照是它跑出来的，删了就复现不了。
    ('../../知识库工作包/01-原始资料/影子片段-全语料-20261029.json', '影子片段 v1（旧快照依据）'),
    ('../../知识库工作包/01-原始资料/影子片段-全语料-v2-20261031.json', '影子片段 v2（分层表头）'),
    ('../../知识库工作包/01-原始资料/片段审核v3c-20261031.json', '七项审核（含表头叶子）'),
    ('../../知识库工作包/01-原始资料/表格评测-v3-20261031.json', '表格评测结果（旧基线）'),
    ('../../知识库工作包/01-原始资料/表格评测-v5-20261031.json', '表格评测结果（新配置，55.9%）'),
    ('../../知识库工作包/01-原始资料/表格评测-配对比较-v5-20261031.json', '配对比较'),
    ('../../知识库工作包/01-原始资料/表格评测-分层渲染-v5-20261031.json', '表格评测结果（分层渲染，73.5%）'),
    ('../../知识库工作包/01-原始资料/表格评测-配对比较-分层渲染-20261031.json', '分层渲染配对比较'),
    ('../../知识库工作包/01-原始资料/表格评测-同名表合并-v5-20261031.json', '表格评测结果（同名表合并，token −37%）'),
    ('../../知识库工作包/01-原始资料/表格评测-配对比较-同名表合并-20261031.json', '同名表合并配对比较'),
    ('../../知识库工作包/01-原始资料/表格评测-基准标注-v5-20261031.json', '表格评测结果（基准标注）'),
    ('../../知识库工作包/01-原始资料/表格评测-配对比较-基准标注-20261031.json', '基准标注配对比较'),
    ('../../知识库工作包/01-原始资料/基准待核定-20261031.json', '计量基准待核定清单'),
    ('../../知识库工作包/01-原始资料/表格评测-精确标签-v5-20261031.json', '表格评测结果（唯一精确标签，82.3%）'),
    ('../../知识库工作包/01-原始资料/表格评测-配对比较-精确标签-20261031.json', '精确标签配对比较'),
    # 保留集：同问法合并成一条 + acceptable_locators，34→33 题
    ('../../知识库工作包/01-原始资料/表格评测集-v6-保留集-20261031.json', '表格题集 v6 保留集'),
    ('../../知识库工作包/01-原始资料/表格评测-保留集-20261031.json', '保留集评测结果（81.8%）'),
    ('../../知识库工作包/01-原始资料/表格评测-配对比较-保留集-20261031.json', '保留集基线与最优比较'),
    ('../../知识库工作包/01-原始资料/表格评测-配对比较-保留集人群-20261031.json', '人群标注前后比较'),
    ('../../知识库工作包/01-原始资料/答案可推导性-保留集-20261031.json', '答案可推导性检验'),
    # 跨模块诊断（只读，未改生产）
    ('../../知识库工作包/01-原始资料/T7两种口径-20261031.json', 'T7 严格/段落两种口径'),
    ('../../知识库工作包/01-原始资料/id对齐诊断-kb_v5-20261031.json', 'kb_v5 与 T7 的 id 对齐'),
    ('../../知识库工作包/01-原始资料/切分对齐-新切分-20261031.json', '新切分与 T7 的对齐'),
    ('../../知识库工作包/01-原始资料/分层核图-20261031.json', '核图客观判定'),
    ('../../知识库工作包/01-原始资料/路由归因-20261031.json', '路由归因'),
]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        for block in iter(lambda: fh.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def _file_entry(path: Path) -> Dict[str, Any]:
    return {'name': path.name, 'bytes': path.stat().st_size,
            'sha256': _sha256(path)}


def _dir_entries(root: Path, pattern: str = '*') -> List[Dict[str, Any]]:
    if not root.exists():
        return []
    out = []
    for p in sorted(root.rglob(pattern)):
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            out.append({'path': rel, 'bytes': p.stat().st_size,
                        'sha256': _sha256(p)})
    return out


def _aggregate(entries: List[Dict[str, Any]]) -> str:
    """目录级指纹：路径+内容哈希按序拼接后再哈希。"""
    h = hashlib.sha256()
    for e in sorted(entries, key=lambda x: x['path']):
        h.update(e['path'].encode('utf-8'))
        h.update(b'\x00')
        h.update(e['sha256'].encode('ascii'))
        h.update(b'\x1e')
    return h.hexdigest()


def build() -> Dict[str, Any]:
    originals = _dir_entries(OFFICIAL, '*.pdf')
    md_files = _dir_entries(MIGRATION / 'md', '*.md')

    mapping = MIGRATION / 'mapping.json'
    dataset = AI / 'eval' / 'datasets' / 't7-v5' / 't7_dataset_v5.json'

    frag_files = sorted(FRAG_DIR.glob('影子片段-*.json')) + \
        sorted(FRAG_DIR.glob('定位映射审核-*.json'))

    code = []
    eval_inputs: List[Dict[str, Any]] = []
    for rel, label in EVAL_INPUTS:
        p2 = (AI / rel).resolve()
        if p2.exists():
            eval_inputs.append({'path': rel, 'label': label,
                                'bytes': p2.stat().st_size,
                                'sha256': _sha256(p2)})
        else:
            eval_inputs.append({'path': rel, 'label': label, 'missing': True})

    for rel in CODE_FILES:
        p = AI / rel
        if p.exists():
            code.append({'path': rel, 'bytes': p.stat().st_size,
                         'sha256': _sha256(p)})

    body: Dict[str, Any] = {
        'manifest_version': MANIFEST_VERSION,
        'frozen_at': '2026-10-29',
        'purpose': '冻结本轮所有结论所依赖的版本',
        'originals': {'count': len(originals), 'files': originals},
        'corpus_md': {'count': len(md_files), 'aggregate': _aggregate(md_files),
                      'files': md_files},
        'mapping': _file_entry(mapping) if mapping.exists() else None,
        'dataset': _file_entry(dataset) if dataset.exists() else None,
        'fragments': [{'name': p.name, 'bytes': p.stat().st_size,
                       'sha256': _sha256(p)} for p in frag_files],
        'model': model_descriptor(MODEL_DIR),
        'code': code,
        'eval_inputs': eval_inputs,
    }
    payload = json.dumps(body, sort_keys=True, ensure_ascii=False).encode('utf-8')
    body['manifest_id'] = hashlib.sha256(payload).hexdigest()
    return body


def verify(path: Path) -> Dict[str, Any]:
    """重算并逐项比对。**只报差异，不自动修。**"""
    old = json.loads(path.read_text(encoding='utf-8'))
    new = build()
    diffs: List[Dict[str, Any]] = []

    for key in ('originals', 'corpus_md', 'mapping', 'dataset',
                'fragments', 'model', 'code'):
        a, b = old.get(key), new.get(key)
        if a == b:
            continue
        diffs.append({'section': key, 'changed': True,
                      'old_digest': _digest(a), 'new_digest': _digest(b)})

    same_id = old.get('manifest_id') == new.get('manifest_id')
    return {'same': not diffs and same_id,
            'old_manifest_id': old.get('manifest_id'),
            'new_manifest_id': new.get('manifest_id'),
            'diffs': diffs}


def _digest(v: Any) -> str:
    return hashlib.sha256(
        json.dumps(v, sort_keys=True, ensure_ascii=False).encode('utf-8')
    ).hexdigest()[:16]


def main() -> int:
    ap = argparse.ArgumentParser(description='冻结/校验版本清单')
    ap.add_argument('--out')
    ap.add_argument('--verify')
    args = ap.parse_args()

    if args.verify:
        r = verify(Path(args.verify))
        print(f"清单：{args.verify}")
        print(f"  old id：{r['old_manifest_id']}")
        print(f"  new id：{r['new_manifest_id']}")
        if r['same']:
            print('结论：一致（所有类别指纹未变）')
            return 0
        print(f"结论：**有 {len(r['diffs'])} 处变化**")
        for d in r['diffs']:
            print(f"  - {d['section']}: {d['old_digest']} → {d['new_digest']}")
        return 1

    m = build()
    if not args.out:
        raise SystemExit('需要 --out 或 --verify')
    p = Path(args.out)
    if p.exists():
        print(f"已存在，拒绝覆盖：{p}", file=sys.stderr)
        return 2
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding='utf-8')

    print(f"已冻结：{p}")
    print(f"  manifest_id：{m['manifest_id']}")
    print(f"  原件 {m['originals']['count']} 份")
    print(f"  语料 md {m['corpus_md']['count']} 份，聚合 {m['corpus_md']['aggregate'][:16]}")
    print(f"  映射 {m['mapping']['sha256'][:16] if m['mapping'] else '缺失'}")
    print(f"  题库 {m['dataset']['sha256'][:16] if m['dataset'] else '缺失'}")
    print(f"  片段文件 {len(m['fragments'])} 个")
    print(f"  模型 configs {len(m['model'].get('configs') or {})} 个，"
          f"权重 {m['model'].get('weights')}")
    print(f"  代码 {len(m['code'])} 个")
    return 0


if __name__ == '__main__':
    sys.exit(main())
