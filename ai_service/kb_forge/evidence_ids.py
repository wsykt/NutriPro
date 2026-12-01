# -*- coding: utf-8 -*-
"""片段身份模型：唯一 ID / 来源身份 / 评分别名 三层分开。

为什么必须分开
--------------
之前为了兼容旧 T7 评分，直接把 `path#表标题` 当作片段 id。后果：

1. **1112 条片段共用一个评分键** —— 1211 行片段去重后只有 112 个 id，
   同一张表的 10 行在索引里是 10 个 chunk，但评分时被当成同一个东西
2. **存储和追溯失去唯一性** —— 拿到一个 id 无法定位到具体哪一行
3. **评分被伪装成标题匹配** —— 命中依赖"PDF 表标题恰好等于题库定位串"，
   而不是"这段证据确实回答了问题"

所以拆成三层：

| 层 | 字段 | 用途 |
|---|---|---|
| 存储/追溯 | `unique_chunk_id` | 索引主键，`sha12:p页码:区域:r行号`，全局唯一 |
| 来源身份 | `source_path` / `table_id` / `row_locator` | 回答"这段来自哪份文件的哪张表哪一行" |
| 评分别名 | `eval_aliases` | **显式**列出可用于评分的键，空表示"不参与旧指标评分" |

关键设计：`eval_aliases` 是**显式声明的**，不是从 id 里猜出来的。
没有经审核的映射就留空 —— 那条片段只进索引、不进旧指标评分，
而不是靠伪装成 `path#标题` 混进命中。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# 质量分层
QUALITY_VALID = 'valid'
QUALITY_AMBIGUOUS = 'ambiguous'
QUALITY_REJECTED = 'rejected'
# **没有审核记录**是独立一档，不是 valid。
#
# 原实现 `classify_quality({}, None)` 直接返回 valid，理由写"审核通过" ——
# 等于"没审 = 通过"，质量门禁可以被一个空 audit 字典整条绕过。
# 现在 None 走 unknown，调用方必须显式把它排除在有效证据之外。
QUALITY_UNKNOWN = 'unknown'

# 这些标记意味着"内容错"而不是"价值存疑"
REJECT_FLAGS = {'merged_rows_suspected'}
# 这些标记意味着"内容可能对但价值存疑"
AMBIGUOUS_FLAGS = {
    'label_only_no_value', 'empty_row_label', 'unit_row',
    'formula_table', 'possible_sub_header',
}


@dataclass
class FragmentIdentity:
    unique_chunk_id: str
    source_path: str
    table_id: str
    row_locator: str
    eval_aliases: List[str] = field(default_factory=list)
    quality: str = QUALITY_AMBIGUOUS
    quality_reason: str = ''
    text: str = ''
    footnote_markers: List[str] = field(default_factory=list)
    # 行标签（首格文字）。通道在"来源排名很靠后"时用它做守卫：
    # 只有当问题里真的点了这个标签，才允许补这条证据。
    label: str = ''
    # **脚注正文**（不只是标记）。
    #
    # 原实现只留 marker，通道渲染成「含脚注 a，须同时给出」——
    # 但"须同时给出"只是提醒模型，条件本身（如「仅适用于成年人」）
    # 从来没进过上下文，评分却按"标记在场"判完整。
    # 每条：{marker, text, binding_level, applies_to}
    footnotes: List[Dict[str, Any]] = field(default_factory=list)
    # **结构化证据**：完整表头路径 / 值格 / 单位 / 脚注。
    # `text` 是检索用的紧凑串（只带叶子列名），`evidence_fields` 是
    # 选中这一行之后用来渲染的完整上下文。两者分开，检索和证据各自验证。
    evidence_fields: Dict[str, Any] = field(default_factory=dict)
    # 表身份：源 hash + 页 + 区域。**不能只用 region id** ——
    # 不同 PDF 各自的 `p1_grid_0` 会被当成同一张表。
    source_sha: str = ''
    page: int = 0
    region: str = ''

    @property
    def table_key(self) -> str:
        """表身份键：`sha12:p页:区域`。跨文件同名区域靠它区分。"""
        return f'{self.source_sha}:p{self.page}:{self.region}'

    def to_dict(self) -> Dict[str, Any]:
        return {
            'unique_chunk_id': self.unique_chunk_id,
            'source_path': self.source_path,
            'table_id': self.table_id,
            'row_locator': self.row_locator,
            'eval_aliases': list(self.eval_aliases),
            'quality': self.quality,
            'quality_reason': self.quality_reason,
            'text': self.text,
            'footnote_markers': list(self.footnote_markers),
            'label': self.label,
            'footnotes': [dict(x) for x in self.footnotes],
            # 手写字段列表最容易漏东西：dataclass 加了字段，序列化没跟上，
            # 下游拿到的永远是空 dict，而"跑完了"看不出区别。
            # 有 test_identity_serializes_evidence_fields 盯着这一行。
            'evidence_fields': dict(self.evidence_fields or {}),
            'source_sha': self.source_sha,
            'page': self.page,
            'region': self.region,
            'table_key': self.table_key,
        }


def classify_quality(frag: Dict[str, Any],
                     audit_ok: Optional[bool] = None) -> Dict[str, str]:
    """定质量分层。审核硬失败或"内容错"标记 → rejected。

    `audit_ok is None` = **没有审核记录** → unknown，不是 valid。
    这条是复核 P1-1 的修复点：没审过的东西不能默认通过。
    """
    flags = set(frag.get('quality_flags') or [])
    if audit_ok is None:
        return {'quality': QUALITY_UNKNOWN, 'reason': '无审核记录'}
    if audit_ok is False:
        return {'quality': QUALITY_REJECTED, 'reason': '审核硬失败'}
    hard = flags & REJECT_FLAGS
    if hard:
        return {'quality': QUALITY_REJECTED, 'reason': '数据错：' + ','.join(sorted(hard))}
    amb = flags & AMBIGUOUS_FLAGS
    if amb:
        return {'quality': QUALITY_AMBIGUOUS, 'reason': '质量标记：' + ','.join(sorted(amb))}
    return {'quality': QUALITY_VALID, 'reason': '审核通过、无质量标记'}


def _sha_of(frag: Dict[str, Any], uid: str) -> str:
    v = (frag.get('source_ref') or {}).get('doc_id') or ''
    if v:
        return v
    # locator 形如 `sha12:p8:region:r0`
    return uid.split(':')[0] if uid.count(':') >= 3 else ''


def _page_of(frag: Dict[str, Any], uid: str) -> int:
    p = (frag.get('source_ref') or {}).get('pdf_page')
    if isinstance(p, int):
        return p
    parts = uid.split(':')
    if len(parts) >= 2 and parts[1].startswith('p'):
        try:
            return int(parts[1][1:])
        except ValueError:
            return 0
    return 0


def _region_of(frag: Dict[str, Any], uid: str) -> str:
    r = (frag.get('source_ref') or {}).get('region_id')
    if r:
        return r
    parts = uid.split(':')
    return parts[2] if len(parts) >= 3 else ''


def build_identity(frag: Dict[str, Any], source_path: str,
                   table_id: str, audit_ok: Optional[bool]) -> FragmentIdentity:
    """从片段记录构造身份。**eval_aliases 只在映射确认后才填。**"""
    q = classify_quality(frag, audit_ok)
    locator = frag.get('locator') or ''
    # 唯一 ID 就用 locator（它本身是 sha12:p:region:r），保证全局唯一
    uid = locator or f"{source_path}#{table_id}#r{frag.get('row')}"
    aliases: List[str] = []
    # 只有"这张表的标题确实是题库定位串"时才给别名。
    # 目前没有经审核的表→定位串映射，所以默认留空。
    # 用 `--assume-title-alias` 打开旧行为做对照实验，结果必须标注是实验态。
    return FragmentIdentity(
        unique_chunk_id=uid,
        source_path=source_path,
        table_id=table_id,
        row_locator=locator,
        eval_aliases=aliases,
        quality=q['quality'],
        quality_reason=q['reason'],
        text=frag.get('text') or '',
        footnote_markers=[n['marker'] for n in (frag.get('footnote_refs') or [])],
        label=frag.get('label') or '',
        footnotes=[{'marker': n.get('marker') or '',
                    'text': n.get('text') or '',
                    'binding_level': n.get('binding_level') or '',
                    'applies_to': n.get('applies_to') or ''}
                   for n in (frag.get('footnote_refs') or [])],
        evidence_fields=frag.get('evidence_fields') or {},
        source_sha=_sha_of(frag, uid),
        page=_page_of(frag, uid),
        region=_region_of(frag, uid),
    )
