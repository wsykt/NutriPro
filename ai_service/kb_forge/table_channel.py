# -*- coding: utf-8 -*-
"""二级表格证据通道：主召回不动，文件内按需补表格证据。

设计约束（来自 docs/76）
------------------------
1. **主召回 Top5 原样保留** —— 表格片段不进主索引，不挤占排名
2. 从命中文本拿到 `source_path`，只在**同源文件内**找表格
3. 不是"整文件所有表格都塞进去"：先取少量候选，再按问题筛
4. 每题最多补 2 个证据单元（实验参数），预算用**真实 tokenizer** 算
5. **核心条件放不下就不注入**，不静默截脚注
6. 空命中 / 表格不可靠 → 直接返回原主召回结果，并记录原因

为什么不做成"同一索引里加片段"
------------------------------
实测（`评测v2`）：把 891 条 valid 片段平铺进同一索引，file 级持平、chunk 级少 1 题。
原因是片段和 md chunk 在同一池里竞争 top-5，只增噪声。

二级通道把"定位原文"和"补充证据"两件事分开：
- 主召回负责"找对文件"
- 通道负责"在这个文件里把表格条件补全"

失败时的行为
------------
所有失败路径都**返回空补充**，主召回结果不变，并给出 `reason`：
    no_main_hit / no_table_in_source / no_relevant_row /
    budget_exceeded / all_rows_rejected
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .chunk_retriever import ChunkRetriever, tokenize

# 每题最多补几个表格证据单元（实验参数，不是定论）
MAX_UNITS = 2
# 补充证据的 token 预算（不含主召回）
TOKEN_BUDGET = 300
# 只在主召回**前 N 位**的文件里找表（实验参数）
#
# 为什么需要这个上限：实测 e05 的 rank-1 是《术语表》（没有表格），
# 通道沿排名往下走到 rank-5 才找到有表的文件，补进来的表格和问题无关。
# 允许走到底 = 用"某处有张表"掩盖"主召回没找到对的文件"。
MAX_SOURCE_RANK = 2


@dataclass
class EvidenceUnit:
    unique_chunk_id: str
    source_path: str
    table_id: str
    text: str
    score: float
    quality: str
    footnote_markers: List[str] = field(default_factory=list)
    tokens: int = 0
    # 来源文件（短名）。**必须进 render**：
    # 实测 `表2.5坚果类食物交换表` 在《成人肥胖》和《儿童青少年肥胖》里同名存在，
    # 行标签也一模一样，只看证据文本分不出是哪份指南的。
    # 不带来源 = 模型会把另一份文件的表当成答案，而且无从发现。
    doc_label: str = ''
    # 同名表在多份文件里出现时置 True，提示"这条有版本歧义"
    ambiguous_title: bool = False
    # **脚注正文**（不只是标记）。空 = 没有脚注。
    footnotes: List[Dict[str, Any]] = field(default_factory=list)
    # 结构化证据（完整表头路径 / 值格 / 单位 / 脚注）。
    # 为空时退回 `text`（旧片段没有这个字段）。
    evidence_fields: Dict[str, Any] = field(default_factory=dict)
    # 内容完全相同、只是来源不同的其它文件。
    #
    # 两份食养指南的表2.1~2.6 全套同名，行标签和值一模一样。多来源补证据时
    # 会各补一条 —— 17/34 题都是这个形态，白占一份 token，还让模型看到
    # 两份一模一样的东西。合并成一条、把另一份记在这里，既不丢可追溯性也不重复。
    # 实测 17 条混入证据**全部**与 gold 正文逐字相同（值/单位/表头/脚注都一样）。
    also_in: List[Dict[str, str]] = field(default_factory=list)
    # 来源之间**内容不一致**（值/单位/表头/脚注任一不同）。
    # 这种绝不能合并：合并等于替原文选了一个数字。
    conflict: bool = False
    # 计量基准：`每份` / `每 100g` / `每人每日` …
    # **只从原文抽，不推断**。空 = 原文这条证据里没声明。
    basis: str = ''
    # 基准是从哪抽到的：`table_title` / `footnote:a` / `unresolved`
    basis_source: str = ''
    # 适用人群：`儿童青少年` / `6～17岁儿童青少年` / `成人` …
    # 空 = 这份来源没有限定人群（通用标准），**不是缺失**。
    population: str = ''
    population_source: str = ''

    def _render_values(self) -> str:
        """按**完整表头路径**渲染值，同组只写一次分组名。

        为什么不能直接用 `text`
        ----------------------
        `text` 是检索用的紧凑串：只带叶子列名（`蛋白质(g) 5.5`），
        刻意省掉上层分组（docs/81：把表头写进检索正文会稀释信号）。
        但**证据**不能省 —— `提供能量和营养成分 / 蛋白质(g)` 少了上面那层，
        就看不出 5.5 是蛋白质；`男性 / 65` 少了"男性"就不知道是谁的量。

        顺序按源表列序，**不重排**：相邻且同组的才合并，
        中间隔了别的列就另起一段，免得把列关系读错。
        """
        vals = (self.evidence_fields or {}).get('values') or []
        if not vals:
            return ''
        parts: List[str] = []
        i = 0
        while i < len(vals):
            v = vals[i]
            path = [re.sub(r'\s+', ' ', x or '').strip()
                    for x in (v.get('header_path') or [])]
            txt = v.get('value_text') or ''
            if len(path) >= 2:
                group = path[0]
                items: List[str] = []
                while i < len(vals):
                    p2 = [re.sub(r'\s+', ' ', x or '').strip()
                          for x in (vals[i].get('header_path') or [])]
                    if len(p2) < 2 or p2[0] != group:
                        break
                    leaf = ' / '.join(p2[1:])
                    items.append(f'{leaf} {vals[i].get("value_text") or ""}'.strip())
                    i += 1
                parts.append(f'{group}：' + '，'.join(items))
            else:
                leaf = path[0] if path else ''
                # 单列也用 `列名 值`（不写冒号）：行标签已经有一个冒号，
                # 再来一个变成 `乳酪：质量 (g)：25（g）`，读起来像两级标签。
                parts.append(f'{leaf} {txt}'.strip() if leaf else txt)
                i += 1
        return '，'.join(p for p in parts if p)

    def render(self) -> str:
        """注入用的文本。**来源、完整表头、脚注正文必须跟着走**。"""
        head = self.table_id
        if self.doc_label:
            head = f'{head}｜{self.doc_label}'
        label = (self.evidence_fields or {}).get('row_label') or ''
        body_text = self._render_values() or self.text
        if label:
            body_text = f'{label}：{body_text}' if body_text else label
        body = f'【{head}】{body_text}'
        if self.footnotes:
            # **正文必须进来**。只写「须同时给出」是提醒模型，不是提供条件 ——
            # 复核复现过：源脚注 `a:仅适用于成年人`，渲染结果里根本没有这句话，
            # 评分却因为 marker 在场判"完整"。
            notes = '；'.join(
                f'{n.get("marker") or "注"}：{n.get("text") or "（正文缺失）"}'
                for n in self.footnotes)
            body += f'（脚注：{notes}）'
        elif self.footnote_markers:
            body += f'（含脚注 {"/".join(self.footnote_markers)}，正文缺失）'
        if self.population:
            body += f'（适用：{self.population}）'
        if self.basis:
            body += f'（基准：{self.basis}）'
        elif self.basis_source == 'unresolved':
            # 标题没写、脚注也没写 → **明确说"没声明"**，不让人/模型自己猜。
            # `250（g）` 到底是每份还是每 100g，是两个完全不同的答案。
            body += '（基准未在原文声明）'
        if self.also_in:
            # 有具体来源时不用再写"同名表可能存在"这种泛提示 —— 两句话并排
            # 反而让人以为有两件事。这里说的是：另一份同名表**已经核对过**，
            # 内容逐字相同，只是来源不同。
            names = '、'.join(x.get('doc_label') or x.get('path') or ''
                              for x in self.also_in)
            body += f'（另见同名表：{names}，内容一致）'
        elif self.ambiguous_title:
            body += '（同名表在其他文件中也存在，须核对来源）'
        if self.conflict:
            body += '（**两份来源数值不一致**，须核对来源后再答复）'
        return body


class TableChannel:
    def __init__(self, fragments: Sequence[Dict[str, Any]], *,
                 tokenizer=None, max_units: int = MAX_UNITS,
                 token_budget: int = TOKEN_BUDGET,
                 allowed_quality: Tuple[str, ...] = ('valid',),
                 max_source_rank: int = MAX_SOURCE_RANK,
                 focus_single_table: bool = False,
                 anchor_boost: float = 0.0,
                 strict_after_rank: int = 2,
                 max_sources: int = 1,
                 label_boost: float = 0.0):
        # 行标签与查询的重合度加权。
        #
        # 为什么需要：`畜肉类（脂肪含量6%～15%）` 和 `畜肉类（脂肪含量<6%）`
        # 在同一张表里，bigram 重叠很高，BM25 靠"词频"分不开；
        # 但用户问的是**哪一个标签**，这是比词频更硬的信号。
        # 默认 0 = 不改变基线排序，只在实验里开。
        self.label_boost = label_boost
        # 允许从**几个来源文件**补证据。
        #
        # 默认 1 = 只从第一个有表的来源补（原行为）。
        # 为什么需要 >1：两份食养指南的表2.1~2.6 全套同名，行标签和值完全一样
        # （`中脂类坚果类 | 20`），主召回把另一份排前面时，单来源必然补错文件，
        # 而且**无从发现**。允许补第二个来源，gold 只要在前 2 个有表文件里就能进来。
        # 代价是第二条可能来自非 gold 文件 —— 所以 `unit_from_wrong_file`
        # 之外还要看"部分命中"有没有涨。
        self.max_sources = max(1, int(max_sources))
        # 表标题加权：行文本里往往不含表标题的词（`表2.5坚果类食物交换表`
        # vs 行内 `中脂类坚果类 质量 20`），表标题命中查询时给一点加成。
        # 默认 0 = 不加权，参数只在实验里改。
        self.anchor_boost = anchor_boost
        # 来源排名超过这个值时，只接受"标签在问题里出现过"的行。
        #
        # 为什么需要：主召回前 2 位常常是没有表格的文件（md 里表头和数据不在
        # 同一个 chunk，查询词「质量/g」匹配不上表体）。放宽到前 5 位能把
        # 覆盖从 16.1% 提到 25.8%，但"补错文件"也从 9.7% 涨到 19.4%。
        # 守卫的作用是：靠后的来源必须**问题里点了这个名字**才用，
        # 避免"某处有张表"被当成"找到了证据"。
        self.strict_after_rank = strict_after_rank
        self.focus_single_table = focus_single_table
        self.max_source_rank = max_source_rank
        self.tokenizer = tokenizer
        self.max_units = max_units
        self.token_budget = token_budget
        self.allowed = set(allowed_quality)
        # 只留允许质量的片段，按 source_path 分组
        self.by_path: Dict[str, List[Dict[str, Any]]] = {}
        # 表标题 → 出现过它的文件集合（**跨全库**，不是单文件）。
        # 只在单文件内统计的话永远只有一个文件，"同名表"永远检测不到 ——
        # 第一版就是这么写的，`ambiguous_title` 一次都没触发过。
        self.title_files: Dict[str, set] = {}
        for f in fragments:
            if f.get('quality') not in self.allowed:
                continue
            self.by_path.setdefault(f.get('source_path') or '', []).append(f)
            t = _title_key(f.get('table_id'))
            if t:
                self.title_files.setdefault(t, set()).add(f.get('source_path') or '')
        self._retrievers: Dict[str, ChunkRetriever] = {}

    # ---------------------------------------------------------------- 内部
    def _retriever(self, path: str) -> Optional[ChunkRetriever]:
        if path in self._retrievers:
            return self._retrievers[path]
        rows = self.by_path.get(path) or []
        if not rows:
            return None
        recs = [{'id': r['unique_chunk_id'], 'path': path,
                 'anchor': r.get('table_id') or '',
                 'text': r.get('text') or ''} for r in rows]
        r = ChunkRetriever(recs)
        self._retrievers[path] = r
        return r

    def _count_tokens(self, text: str) -> int:
        if self.tokenizer is None:
            # 没有分词器时按 1.378 字/token 估（实测值），并在结果里标注是估算
            return int(len(text) / 1.378) + 1
        return len(self.tokenizer(text, add_special_tokens=True,
                                  truncation=False)['input_ids'])

    # ---------------------------------------------------------------- 主接口
    def supplement(self, query: str, main_hits: Sequence[Dict[str, Any]]
                   ) -> Dict[str, Any]:
        """在主召回结果内补表格证据。

        @param main_hits 主召回 Top5，每项需有 `path`（和可选 `score`/`rank`）
        @return {units, reason, token_cost, considered_paths, token_estimated}
        """
        out: Dict[str, Any] = {
            'units': [], 'reason': None, 'token_cost': 0,
            'considered_paths': [], 'token_estimated': self.tokenizer is None,
            'candidates': 0,
            # 选中的表标题（调试/复核用）：回答"补进来的是哪张表"
            'table_id': None, 'table_candidates': 0,
            # 因为"内容完全一致"而合并掉几条（省下的 token 不计入 token_cost）
            'merged': 0,
        }
        if not main_hits:
            out['reason'] = 'no_main_hit'
            return out

        # 只在主召回**前 max_source_rank 位**里找有表格的源文件。
        # 走太深会把"主召回没找对文件"变成"从某个低排名文件里硬补一段"。
        #
        # 收集**所有**候选来源（而不是第一个），由 `max_sources` 决定用几个：
        # 同名表在两份指南里并存时，第一个来源未必是 gold 所在那份。
        sources: List[Tuple[str, int]] = []
        for rank, h in enumerate(main_hits[:self.max_source_rank], 1):
            p = h.get('path') or ''
            out['considered_paths'].append(p)
            if p and p in self.by_path and all(p != s[0] for s in sources):
                sources.append((p, rank))
        out['source_ranks'] = [r for _, r in sources]
        out['source_rank'] = sources[0][1] if sources else None
        if not sources:
            out['reason'] = 'no_table_in_source'
            return out

        # 每个来源最多补几条。max_units=2 / max_sources=2 → 每源 1 条。
        # 不是"能塞几条塞几条"：第二条一旦来自另一份文件的同名表，
        # 模型会看到两个互斥的数字，比只给一条更难判。
        per_source = max(1, self.max_units // self.max_sources)

        used = 0
        for src_idx, (path, rank) in enumerate(sources[:self.max_sources]):
            if len(out['units']) >= self.max_units:
                break
            retr = self._retriever(path)
            if retr is None:
                continue

            # 候选池要比"最终要几条"大得多：精确匹配的行常常**不在前 6**。
            # 实测 `4 岁3 月` 那张 335 行的表里，gold 行排在第 6 名之外，
            # 硬提也提不到 —— 池子太小，规则等于没接。
            # 40 条对最大的表（335 行）足够，排序成本可以忽略。
            ranked = retr.search(query, top_k=self.max_units * 20, dedup='part',
                                 anchor_boost=self.anchor_boost)
            out['candidates'] += len(ranked)
            if not ranked:
                continue

            rows_by_id = {r['unique_chunk_id']: r for r in self.by_path[path]}

            # 行标签加权：**行内标签和问题里那个名字有多像**。
            # 只影响排序，不改变"有没有分"（score<=0 的照样排除），
            # 所以不会凭空造出一条证据。
            if self.label_boost > 0:
                ranked = sorted(
                    ranked,
                    key=lambda sc: -(sc.score * (1 + self.label_boost * _label_score(
                        (rows_by_id.get(sc.id) or {}).get('label') or '', query))))
                # **唯一精确匹配**直接提到第一位。
                #
                # 为什么需要：`4 岁3 月` 和 `2 岁3 月` 在同一张表里，
                # `15.0～` 和 `6.0～` 也是 —— bigram 重叠很高，软加权压不住。
                # 但用户问的是**哪一个标签**，这是硬信号。
                #
                # 只在"**有且仅有一行**完整包含该标签"时才干预：
                # 多行都匹配说明标签本身没有区分度（如 `3～`），这时猜哪行都是错的。
                hit = _unique_exact_label(ranked, rows_by_id, query)
                if hit is not None:
                    ranked = [hit] + [sc for sc in ranked if sc.id != hit.id]

            # 表级打分（**默认不据此过滤**）。
            #
            # 假设是"两条证据来自同一张表更连贯"，但实测**没被支持**：
            # 表格专项 15 题上，单表聚焦 完整 33.3%（5/15），
            # 允许跨表 完整 40.0%（6/15）—— 聚焦反而少 1 题。
            # 所以默认 `focus_single_table=False`，保留开关做对照。
            # 表标题仍然算出来写进 `out['table_id']`，供复核"补进来的是哪张表"。
            best_table, best_score = None, 0.0
            for sc in ranked:
                if sc.score <= 0:
                    continue
                tid = (rows_by_id.get(sc.id) or {}).get('table_id') or ''
                if sc.score > best_score:
                    best_table, best_score = tid, sc.score
            if src_idx == 0:
                out['table_id'] = best_table
                out['table_candidates'] = len(
                    {(rows_by_id.get(r['unique_chunk_id']) or {}).get('table_id')
                     for r in self.by_path[path]})

            taken_here = 0
            for sc in ranked:
                if len(out['units']) >= self.max_units:
                    break
                if taken_here >= per_source:
                    break
                if sc.score <= 0:
                    continue
                # 同一行已经补过（跨来源同名表时可能出现同一 locator）就不重复
                if any(u.unique_chunk_id == sc.id for u in out['units']):
                    continue
                meta = rows_by_id.get(sc.id) or {}
                if (self.focus_single_table and best_table
                        and (meta.get('table_id') or '') != best_table):
                    continue
                if rank > self.strict_after_rank:
                    if not _label_in_query(meta.get('label') or '', query):
                        continue
                unit = EvidenceUnit(
                    unique_chunk_id=sc.id, source_path=path,
                    table_id=meta.get('table_id') or sc.anchor or '',
                    text=sc.text, score=sc.score,
                    quality=meta.get('quality') or '',
                    footnote_markers=meta.get('footnote_markers') or [],
                    footnotes=meta.get('footnotes') or [],
                    evidence_fields=meta.get('evidence_fields') or {},
                    doc_label=_doc_label(path),
                    ambiguous_title=len(self.title_files.get(
                        _title_key(meta.get('table_id')), ())) > 1)
                unit.population, unit.population_source = _resolve_population(
                    meta.get('table_id') or sc.anchor or '', unit.doc_label,
                    unit.evidence_fields)
                unit.basis, unit.basis_source = _resolve_basis(
                    meta.get('table_id') or sc.anchor or '',
                    unit.footnotes, unit.evidence_fields,
                    (unit.evidence_fields or {}).get('row_label') or '')
                # 有标记但正文缺失 → **不注入**。
                # 只给标记等于告诉模型"这里有个条件"却不给条件，
                # 比不给更危险（模型会自行假设条件）。
                if unit.footnotes and any(not (n.get('text') or '').strip()
                                          for n in unit.footnotes):
                    out['reason'] = 'footnote_text_missing'
                    continue
                # 内容完全相同、只是来源不同 → 合并，不重复注入。
                # 实测 17/34 题的第二条证据与第一条**逐字相同**（同名表），
                # 白占一份 token，还让模型看到两份一样的东西。
                fp = _evidence_fingerprint(unit)
                dup = next((u for u in out['units']
                            if _evidence_fingerprint(u) == fp), None)
                if dup is not None:
                    before = dup.tokens
                    # **身份必须一起留**：合并只是渲染去重，
                    # 追溯要能指回"用户问的那份文件"。只留 path 的话，
                    # 评测按 locator 找 gold 会找不到，完整率凭空掉一半。
                    dup.also_in.append({
                        'path': path, 'doc_label': unit.doc_label,
                        'unique_chunk_id': unit.unique_chunk_id,
                        'table_id': unit.table_id})
                    after = self._count_tokens(dup.render())
                    if used - before + after <= self.token_budget:
                        used += after - before
                        dup.tokens = after
                        out['merged'] += 1
                        taken_here += 1
                        continue
                    dup.also_in.pop()   # 加提示也放不下 → 退回，走正常路径

                # 同一行（row_label 相同）但内容不同 → **两份来源互相矛盾**。
                # 不能合并、也不能只留一条：合并等于替原文选了一个数字。
                lab = _norm_label(unit.evidence_fields.get('row_label'))
                if lab:
                    for u in out['units']:
                        if _norm_label(u.evidence_fields.get('row_label')) == lab:
                            u.conflict = True
                            unit.conflict = True
                            break

                unit.tokens = self._count_tokens(unit.render())
                # **预算不够就整条不注入**，不截断（截断会把脚注丢掉）
                if used + unit.tokens > self.token_budget:
                    out['reason'] = 'budget_exceeded'
                    break
                used += unit.tokens
                out['units'].append(unit)
                taken_here += 1
            if out['reason'] == 'budget_exceeded':
                break

        out['token_cost'] = used
        if out['units']:
            # 补到了东西，就不该再报"整条都没给"的原因。
            # `footnote_text_missing` 是某一行被跳过，不是整个通道失败 ——
            # 原来它会把"补到了别的行"误标成"通道拦截"。
            # `budget_exceeded` 保留：它说明确实有内容因为预算没进来，是有用的观测。
            if out['reason'] in (None, 'footnote_text_missing'):
                out['reason'] = 'supplemented'
        elif out['reason'] is None:
            out['reason'] = 'no_relevant_row'
        return out


# 基准线索：只认**原文写出来的**表达，不做换算、不推断。
RE_BASIS_TITLE = [
    (re.compile(r'[（(]\s*/\s*份\s*[)）]'), '每份'),
    (re.compile(r'[（(]\s*每\s*份\s*[)）]'), '每份'),
    (re.compile(r'[（(]\s*/\s*100\s*g\s*[)）]', re.I), '每 100g'),
    (re.compile(r'每\s*100\s*g'), '每 100g'),
    (re.compile(r'每\s*日|/\s*日|每人每日'), '每人每日'),
    (re.compile(r'[（(]\s*kg\s*/\s*m'), 'kg/m²'),
    (re.compile(r'[（(]\s*/\s*交换份\s*[)）]'), '每交换份'),
]
RE_BASIS_NOTE = re.compile(
    r'(每份[^。；，]{0,16}|每\s*100\s*g[^。；，]{0,10}|可食部[^。；，]{0,10})')
# 表头里的比值形式：`mg/g蛋白质`、`g/100g`。
# 分子必须是单位 token —— `质量 / g` 里的斜杠是列名分隔，不是分数。
RE_UNIT_RATIO = re.compile(
    r'(?<![A-Za-z])(?:kcal|kJ|mg|kg|mL|ml|g|%)\s*/\s*'
    # 分母可能是 `g蛋白质`、`100g` —— 字母后面还要吃掉中文，
    # 否则 `mg/g蛋白质` 只捕获到 `g`，基准变成"每 g"（丢掉"蛋白质"）。
    # 分母可能是 `g蛋白质`、`g 蛋白质`、`100g` —— 中文前可能带空格，
    # 不吃掉空格后面那截，`mg/g 蛋白质` 会变成"每 g"（丢掉"蛋白质"）。
    r'(\d*\s*(?:[A-Za-z%]+(?:\s*[\u4e00-\u9fff]+)*|[克毫克千卡千焦份]+))')
# 行标签里的"每人每日"（`1人1日配餐目标`）
RE_PER_DAY = re.compile(r'\d+\s*人\s*\d+\s*日|每人每日|每日')


# 人群词。**长的放前面**：`儿童青少年` 必须比 `儿童` 先匹配，
# 否则 `6～17岁儿童青少年` 会被截成 `儿童`，丢掉年龄段和"青少年"。
RE_POP = re.compile(
    r'(婴幼儿|学龄前儿童|儿童青少年|青少年|儿童|成人|孕妇|乳母|老年人|老年|'
    r'男童|女童|男性|女性)')
# 年龄段**不抽**：anchor 去空格后 `表5.4 6～17岁` 变成 `表5.46～17岁`，
# 表号末位和数据粘在一起，正则分不清 `5.4|6～17岁` 和 `5.46|17岁`。
# 宁可只给人群词（`儿童青少年`），也不给一个可能错的年龄段。


def _resolve_population(table_id: str, doc_label: str,
                        evidence_fields: Dict[str, Any]) -> Tuple[str, str]:
    """这条证据适用于谁。返回 `(population, source)`。

    顺序：**表标题 > 来源文件 > 表头**。

    为什么表标题优先：`表5.4 6～17岁儿童青少年性别年龄别BMI…`
    比文件名 `食养指南 儿童青少年肥胖` 更具体（多了年龄段）。

    为什么空着不写"未限定"
    --------------------
    `健康食堂建设管理规范`、`预包装食品蛋白质含量标示规范` 这类是**通用标准**，
    没有人群限定是**正确的**，不是缺失。写"未限定人群"只会制造噪声。
    这和基准不一样 —— 基准缺失是真危险（每份 vs 每 100g），必须明说。
    """
    # **先剥掉表号**：anchor 去空格后 `表5.4 6～17岁` 变成 `表5.46～17岁`，
    # 直接匹配年龄段会把表号的末位吃进去，得到 `46～17岁`。
    m = RE_POP.search(table_id or '')
    if m:
        return m.group(1), 'table_title'
    m = RE_POP.search(doc_label or '')
    if m:
        return m.group(1), 'doc_label'
    # 表头里的人群（`男童`/`女童`）只说明这一列是谁的，不是整表人群 ——
    # 它已经在 header_path 里进了证据，这里不重复标。
    return '', ''


def _resolve_basis(table_id: str, footnotes: List[Dict[str, Any]],
                   evidence_fields: Dict[str, Any],
                   row_label: str = '') -> Tuple[str, str]:
    """确定这条证据的计量基准。返回 `(basis, source)`。

    顺序：**表标题 > 脚注 > 未声明**。

    为什么必须显式标"未声明"
    ----------------------
    `表2.2蔬菜类食物交换表` 标题里没有 `（/份）`，脚注也没写每份 ——
    那个 `250（g）` 到底是每份还是每 100g，是两个完全不同的答案。
    实测 13 张表里只有 2 张标题带基准，其余靠脚注或根本没写。
    让模型自己按常识补，就是把"不知道"伪装成"知道"。

    也**不做换算**：`每份相当于70g` 不换算成 `每 100g`，因为换算要连数值一起改。
    """
    # 1) 表标题（`表2.1谷薯杂豆类食物交换表（/份）`）
    #
    # 「相当于 50g 瘦猪肉」也是基准：这类表是**等价换算表**，
    # 数值的单位不是重量而是"相当于多少某食物"。不认这种，
    # `表A.5 蛋白质含量相当于50g瘦猪肉的禽畜肉` 会被判成"未声明"。
    m_eq = re.search(r'相当于\s*(\d+\s*g)\s*([\u4e00-\u9fff]{1,10})?',
                     table_id or '')
    if m_eq:
        # 只留到"的"之前：`相当于50g瘦猪肉的禽畜肉` → `相当于 50g瘦猪肉`
        tail = (m_eq.group(2) or '').split('的')[0]
        return f'相当于 {m_eq.group(1)}{tail}', 'table_title'
    for pat, label in RE_BASIS_TITLE:
        if pat.search(table_id or ''):
            return label, 'table_title'
    # 2) 表头里的比值（`mg/g蛋白质` → 每 g 蛋白质；`g/100g` → 每 100g）
    for v in (evidence_fields or {}).get('values') or []:
        for h in reversed(v.get('header_path') or []):
            m = RE_UNIT_RATIO.search(h or '')
            if m:
                return f'每 {re.sub(chr(32) + "+", " ", m.group(1)).strip()}', 'header_ratio'
    # 3) 脚注正文（`a：表中给出的每份食品质量均为可食部质量。`）
    for n in footnotes or []:
        m = RE_BASIS_NOTE.search(n.get('text') or '')
        if m:
            t = re.sub(r'\s+', '', m.group(1))
            # 脚注原文常是「每份食品质量均为可食部质量」，念起来太长；
            # 只保留两个关键信息，不改变含义。
            if '每份' in t and '可食部' in t:
                t = '每份（可食部）'
            return t, f"footnote:{n.get('marker') or ''}"
    # 4) 行标签或**值文本**里写了"1人1日"（配餐目标表）。
    #    这类表的值是 `1人1日配餐目标 300`，线索在值里不在标签里。
    if RE_PER_DAY.search(row_label or ''):
        return '每人每日', 'row_label'
    for v in (evidence_fields or {}).get('values') or []:
        if RE_PER_DAY.search(v.get('value_text') or ''):
            return '每人每日', 'value_text'
    # 5) 没声明。只有"有数值"的行才值得提示 —— 纯标签行没基准可言。
    has_value = any(re.search(r'\d', (v.get('value_text') or ''))
                    for v in (evidence_fields or {}).get('values') or [])
    return '', ('unresolved' if has_value else '')


def _norm_label(label: Any) -> str:
    return re.sub(r'\s+', '', label or '')


def _evidence_fingerprint(u: 'EvidenceUnit') -> tuple:
    """证据内容指纹：**不含来源**，只含"说的是什么"。

    合并判据必须严格到"逐字相同"：值、每一级表头、单位、脚注标记与正文。
    只比数值不够 —— `25` 在 `g` 和 `mg` 下是两个答案，
    挂在不同人群表头下也是两个答案。
    """
    ef = u.evidence_fields or {}
    label = _norm_label(ef.get('row_label'))
    vals = tuple(
        (re.sub(r'\s+', '', v.get('value_text') or ''),
         tuple(re.sub(r'\s+', '', x or '') for x in (v.get('header_path') or [])),
         re.sub(r'\s+', '', v.get('unit') or ''))
        for v in ef.get('values') or [])
    notes = tuple(sorted((n.get('marker') or '',
                          re.sub(r'\s+', '', n.get('text') or ''))
                         for n in u.footnotes))
    if not vals:
        return (label, (re.sub(r'\s+', '', u.text or ''),), notes,
                _norm_label(u.basis))
    # 基准也算进指纹：一份标题写了 `（/份）`、另一份没写，
    # 那"内容相同"只是数值巧合，来源声明并不等价。
    return (label, vals, notes, _norm_label(u.basis))


def _title_key(title: str) -> str:
    """表标题的比较键：去掉所有空白。

    `表2.5坚果类食物交换表`（成人肥胖）和 `表2.5 坚果类食物交换表`
    （儿童青少年肥胖）只差一个空格，按原串比较就永远不是同一张表，
    "同名表"检测会全程失效。
    """
    return re.sub(r'\s+', '', title or '')


def _doc_label(path: str) -> str:
    """从 md 路径取一个短文件标签，用于证据里标注来源。"""
    base = (path or '').rsplit('/', 1)[-1]
    base = re.sub(r'\.md$', '', base)
    # 去掉 `TCNSS 012-2021 ` 这种标准号前缀，留人名能读的部分
    base = re.sub(r'^TCNSS\s*\d{3}-\d{4}\s*', '', base)
    return base.strip()


def _unique_exact_label(ranked, rows_by_id, query):
    """候选里**有且仅有一行**的行标签完整出现在问题里 → 返回那一行。

    多行都完整匹配时不干预（标签没区分度，如 `3～`）。
    标签长度 < 2 不参与（单字标签几乎必然误匹配）。
    """
    q = re.sub(r'\s+', '', query or '')
    if not q:
        return None
    hits = []
    for sc in ranked:
        lab = re.sub(r'\s+', '', (rows_by_id.get(sc.id) or {}).get('label') or '')
        if len(lab) >= 2 and lab in q:
            hits.append(sc)
    return hits[0] if len(hits) == 1 else None


def _label_score(label: str, query: str) -> float:
    """行标签与查询的重合度（0~1）。

    用字符二元组覆盖率而不是子串：`中脂类坚果类（脂肪为 20%～40%）`
    这种标签几乎不可能整串出现在问题里，但它的一半二元组都会命中。
    与 `_label_in_query` 同一套判据 —— 那里当布尔闸门用，这里当权重用。
    """
    lab = re.sub(r'\s+', '', label or '')
    qry = re.sub(r'\s+', '', query or '')
    if not lab or not qry:
        return 0.0
    if lab in qry:
        return 1.0
    if len(lab) < 2:
        return 0.0
    grams = {lab[i:i + 2] for i in range(len(lab) - 1)}
    hit = sum(1 for g in grams if g in qry)
    return hit / len(grams)


def _label_in_query(label: str, query: str) -> bool:
    """行标签是否在问题里被点名。用于"靠后来源"的守卫。

    判据用**字符二元组覆盖率**而不是子串：问题里常带书名号、括号、
    空格，`中脂类坚果类（脂肪为 40%）` 这种标签几乎不可能整串出现在问题里，
    但它的一半二元组都会命中。
    """
    lab = re.sub(r'\s+', '', label or '')
    qry = re.sub(r'\s+', '', query or '')
    if not lab or not qry:
        return False
    if lab in qry:
        return True
    if len(lab) < 2:
        return False
    return _label_score(label, query) >= 0.5


def build_channel(fragments: Sequence[Dict[str, Any]], *,
                  allowed_quality: Tuple[str, ...] = ('valid',),
                  tokenizer=None, max_units: int = MAX_UNITS,
                  token_budget: int = TOKEN_BUDGET,
                  max_source_rank: int = MAX_SOURCE_RANK,
                  focus_single_table: bool = False,
                  anchor_boost: float = 0.0,
                  strict_after_rank: int = 2,
                  max_sources: int = 1,
                  label_boost: float = 0.0) -> TableChannel:
    return TableChannel(fragments, tokenizer=tokenizer, max_units=max_units,
                        token_budget=token_budget,
                        allowed_quality=allowed_quality,
                        max_source_rank=max_source_rank,
                        focus_single_table=focus_single_table,
                        anchor_boost=anchor_boost,
                        strict_after_rank=strict_after_rank,
                        max_sources=max_sources,
                        label_boost=label_boost)


def relevance_proxy(query: str, unit: EvidenceUnit, min_overlap: int = 2) -> bool:
    """补充证据的相关性**代理指标**。

    只查"问题和这条证据是否至少共享 2 个内容词"。这不是相关性判定 ——
    真正的相关性要等表格专项题集（有 gold 才能判）。这里只用来发现
    "明显不相关却注入了"的情况。
    """
    q = set(tokenize(query))
    t = set(tokenize(unit.text)) | set(tokenize(unit.table_id))
    # 去掉单字（中文 bigram 之外的单字区分度太低）
    q = {x for x in q if len(x) >= 2}
    t = {x for x in t if len(x) >= 2}
    return len(q & t) >= min_overlap
