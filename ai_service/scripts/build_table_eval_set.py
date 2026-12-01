# -*- coding: utf-8 -*-
"""生成**表格专项评测集草稿**（table-eval-v1）。

定位
----
这是**草稿生成器，不是出题器**。它做的是「从已审核通过的表格片段里，
挑出能被表格唯一回答的问题骨架，并把 gold 证据绑好」；
措辞是否自然、是否值得问、答案是否符合专业判断，**都要人复核**。
所以每条都带 `review_status: draft` 和 `needs_human: [...]`。

为什么不复用 T7
---------------
T7 的 `relevant_ids` 指向 md 章节标题，表格片段的锚点是 PDF 表标题 ——
两套命名体系，片段在 T7 里几乎不可能命中（去重后 112 个锚点只有 1 个能对上）。
拿 T7 评表格方案，量到的是命名体系差异，不是表格质量。
所以这里建**独立题集**：gold 直接绑到 `locator`（sha:页:区域:行），
不经过 md 标题。

四类题（对应「证据相关性」和「条件完整性」两个维度）
--------------------------------------------------
| 类型 | 问什么 | 必要条件（缺了就算不完整） |
|---|---|---|
| unit | 某格的数值 | 单位（`mg/100g` 这类） |
| range | 某值属于哪一级 | 分级界限行本身 |
| footnote | 某值在什么条件下适用 | 脚注标记 + 脚注正文 |
| group | 某个分组下的值 | 表头链路里的分组名 |

`required` 字段就是判分依据：证据里必须出现这些东西，才算「完整」。
只出现数值、没有单位/脚注 → 记为 `partial`，不算通过。

用法
----
    python scripts/build_table_eval_set.py --fragments <frag.json> \
        --audit <audit_v2.json> --out table-eval-v1.json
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

SCHEMA = 'table-eval-v1'
# 每类最多几题。
#
# 扩到 40+ 的目的不是"题多好看"，是为了能**切分调参集/测试集**：
# 15 题的时候任何改动都只能看总数，分不出"真的变好"还是"噪声"。
# 目标 40~50：unit 14 / footnote 12 / group 10 / range 6。
#
# v3 扩到 31 题后仍然不够：31 题里 4 题是同一个问法（「油、盐」），
# 两折方差 12pp 大于任何改动效应。v4 再扩到 ~70，并挡掉多值串标签。
PER_TYPE_CAP = {'unit': 24, 'range': 10, 'footnote': 20, 'group': 16}
# 同一文件同一类型最多几题（防止一份文件垄断题集）
PER_FILE_TYPE_CAP = 10
# 单个值文本最长多少字（太长的当说明文字，不当答案）
MAX_VALUE_CHARS = 24
# 同一个标签最多出现在几张表里；超过就认为**没有区分度**，不出题。
#
# `加餐` 在 5 张表里都有，出出来的题问法一模一样
# （「加餐」这个数值在什么条件下适用？），gold 却各不相同 ——
# 这既不是"难题"也不是"检索失败"，是题本身没有唯一答案。
# v4 里这种重复占 39 题的 10%，全部落到"未路由"，把指标往下拉。
MAX_LABEL_TABLES = 3

RE_NUM = re.compile(r'\d')
RE_UNIT = re.compile(
    r'(?:kcal|kJ|mg|kg|mL|ml|cm|g|%|克|毫克|毫升|千卡|千焦)')
# 分级类关键词：出现在表头/标签里就说明这张表是分级表
RE_GRADE = re.compile(r'(?:分级|等级|界限|类别|分类)')
# 占位符，不是答案
PLACEHOLDERS = {'—', '-', '–', '/', 'N/A', 'n/a', '无', '不适用', ''}
# 单位表达式（`mg/100g`）—— 判"括号里是不是纯单位"时要先剥掉它
RE_UNIT_EXPR = re.compile(r'[A-Za-z%]+\s*/\s*\d+\s*[A-Za-z%]*')
# 纯表头词，不是食物/项目名。拿它们出题会得到「类别的范围是多少」这种废题。
HEADER_WORDS = {'类别', '分类', '等级', '分级', '项目', '名称', '序号',
                '食物类别', '指标', '内容', '说明', '备注'}
# 界限值形态：带比较符或范围符，且含数字
RE_BOUNDARY = re.compile(r'\d[^，,。]{0,12}[～~\-<≤>≥＜＞]|[～~\-<≤>≥＜＞][^，,。]{0,6}\d')


def _norm(s: str) -> str:
    """压掉换行和多余空白 —— 表头里常有 `能量\n(kcal)` 这种断行。"""
    return re.sub(r'\s+', ' ', s or '').strip()


def _table_key_of(frag: Dict[str, Any]) -> str:
    """`sha12:p8:p8_grid_0`。locator 本身就是这个格式的前三段。"""
    parts = (frag.get('locator') or '').split(':')
    return ':'.join(parts[:3]) if len(parts) >= 3 else ''


def _stable_key(s: str) -> str:
    return hashlib.sha256(s.encode('utf-8')).hexdigest()


RE_DOC_NAME = re.compile(r'《[^》]*》')


def _strip_doc_name(q: str) -> str:
    """去掉题面里的 `《文件名》`，得到"不知道出处"的问法。"""
    out = RE_DOC_NAME.sub('', q or '')
    out = re.sub(r'\s+', ' ', out).strip()
    return out.lstrip('中，, ')


def _file_stem(source_file: str) -> str:
    return re.sub(r'\.pdf$', '', source_file or '')


def _is_single_number(v: Dict[str, Any]) -> bool:
    """答案里只有一个数、没有并列项。

    `全天总用量：植物油21g，盐＜5g` 这种是**多值串**，拿它出「是多少」的题
    没有唯一答案，判分也没法判。实测不筛的话 6 道 unit 题里 3 道都是
    「油、盐」，题集多样性直接塌掉。
    """
    t = v.get('text') or ''
    if any(ch in t for ch in '，,、；;'):
        return False
    # 数**数字个数**，不是数字字符数。
    # `250~400` 是 2 个数字（合法的范围答案），
    # 但按字符数会算成 6 个 → 被误杀。这是第一版把 869 行全筛掉的原因。
    nums = re.findall(r'\d+(?:\.\d+)?', t)
    return 1 <= len(nums) <= 2


def _is_answer_value(v: Dict[str, Any]) -> bool:
    t = (v.get('text') or '').strip()
    if t in PLACEHOLDERS or len(t) > MAX_VALUE_CHARS:
        return False
    return bool(RE_NUM.search(t))


def _unit_of(v: Dict[str, Any]) -> Optional[str]:
    """值里带的单位。

    **括号里必须是纯单位**。`25（g）` 是单位注释，`苹果（200g）` 不是 ——
    后者括号里是数量，把它当单位会得到 `required={'unit': '200g'}`，
    判分时永远不可能满足。
    """
    t = v.get('text') or ''
    m = re.search(r'（([^（）]+)）', t)
    if m:
        inner = m.group(1).strip()
        rest = RE_UNIT_EXPR.sub('', inner)
        if RE_UNIT.search(inner) and not re.search(r'\d', rest):
            return inner
        return None
    m2 = re.search(r'(?:kcal|kJ|mg|kg|mL|ml|cm|g|%|克|毫克|毫升|千卡|千焦)\s*$', t)
    return m2.group(0).strip() if m2 else None


def _unit_from_path(path: List[str]) -> Optional[str]:
    """从表头链路里取单位：`['含量','赖氨酸','mg/g蛋白质']` → `mg/g蛋白质`。

    取**最后一个**命中的 —— 越靠下越具体（和片段层的传播规则一致）。
    """
    found = None
    for h in path:
        t = _norm(h)
        if not t:
            continue
        if len(t) <= 12 and re.fullmatch(r'[A-Za-z%][\w%/·（）()]*', t) and RE_UNIT.search(t):
            found = t
            continue
        m = re.search(r'[/(（]\s*[（(]?\s*([^()（）\s]+)\s*[)）]?', t)
        if m:
            u = re.sub(r'[：:，,。.；;、]+$', '', m.group(1))
            if u and RE_UNIT.search(u):
                found = u
    return found


def _footnote_markers(frag: Dict[str, Any]) -> List[str]:
    """本行涉及的脚注标记，**去重并排序**。

    不去重会得到 `['1','1','*','1','*']` —— 那是"这一行有 5 个标记引用"，
    不是"需要 5 个不同标记"。判分要求集合包含，重复项没意义还会让
    `required` 看起来像有 5 个条件。
    """
    return sorted({n['marker'] for n in (frag.get('footnote_refs') or [])})


def _is_single_entity(label: str) -> bool:
    """标签是不是**一个**东西。

    `油、盐` 是两样东西，`蔬菜、水果` 也是。拿它出题会得到
    「「油、盐」这个数值在什么条件下适用？」—— 这句话没有唯一答案，
    判分也没法判。v3 里这种题有 4 道（同一个问法重复 4 次，gold 各不相同），
    占了 31 题的 13%，而且**全部**落到"未路由"。

    原来只有 `unit` 类挡多值串（`_is_single_number` 查值），
    footnote/group/range 三类都没挡标签 —— 这是题集缺陷，不是检索缺陷。
    """
    return not re.search(r'[、，,；;]', label or '')


def _make_question(kind: str, frag: Dict[str, Any], value: Dict[str, Any]
                   ) -> Optional[Dict[str, Any]]:
    """按类型造一条草稿题。造不出来返回 None（不硬凑）。"""
    stem = _file_stem(frag.get('source_file'))
    label = _norm(frag.get('label'))
    col = ' / '.join(_norm(h) for h in (value.get('header_path') or []))
    val = _norm(value.get('text'))
    if not label or not stem:
        return None
    if not _is_single_entity(label):
        return None

    base = {
        'source_file': frag.get('source_file'),
        'source_path': None,          # 由调用方按 pdf→md 映射补
        'table_id': frag.get('region_id'),
        'region_label': frag.get('region_label'),
        'pdf_page': (frag.get('source_ref') or {}).get('pdf_page'),
        'gold_locator': frag.get('locator'),
        'gold_table_fragments': [],   # 由调用方补：同表所有行 locator
        # 表身份 = sha + 页 + 区域。切分和"同表判定"都用它，不用 region 单独比。
        'table_key': _table_key_of(frag),
        'table_title': (frag.get('region_label') or ''),
        'gold_answer_text': val,
        'gold_label': label,
        'gold_column': col or None,
        'required': {},
        'review_status': 'draft',
        'human_verified': False,
        'needs_human': ['措辞是否自然', '是否值得问', '答案是否符合专业判断'],
        'provenance': {
            'generator': 'build_table_eval_set_v1',
            'note': '由已审核片段自动生成，未经人工复核，不得作为对外结论。',
        },
    }

    if kind == 'unit':
        # 单位可能写在值里（`25（g）`，由表头传播补上），也可能只在表头链路里
        # （`含量 / 赖氨酸 / mg/g蛋白质` 配一个裸数字 `70`）。
        # 两种都算「这个数值带量纲」，题目的判分要求一样。
        u = _unit_of(value) or _unit_from_path(value.get('header_path') or [])
        if not u:
            return None
        base['question'] = (f'《{stem}》中「{label}」'
                            + (f'的「{col}」' if col else '') + '是多少？')
        base['required'] = {'unit': u}
        base['eval_dimension'] = ['evidence_relevance', 'condition_completeness']
        return base

    if kind == 'footnote':
        marks = _footnote_markers(frag)
        if not marks:
            return None
        base['question'] = (f'《{stem}》中「{label}」'
                            + (f'的「{col}」' if col else '')
                            + '这个数值在什么条件下适用？')
        # 要求**正文**，不只是标记。
        # 只查字母在场等于"条件给了"，而条件本身可能根本没进证据（复核 P1-2）。
        base['required'] = {
            'footnote_markers': marks,
            'footnote_texts': [
                {'marker': n.get('marker') or '', 'text': n.get('text') or ''}
                for n in (frag.get('footnote_refs') or [])],
        }
        base['eval_dimension'] = ['evidence_relevance', 'condition_completeness']
        return base

    if kind == 'group':
        path = value.get('header_path') or []
        if len(path) < 2:
            return None
        group = path[0]
        leaf = path[-1]
        base['question'] = (f'《{stem}》中，{group}的「{label}」'
                            f'「{leaf}」是多少？')
        base['required'] = {'header_path': [_norm(h) for h in path]}
        base['eval_dimension'] = ['evidence_relevance', 'condition_completeness']
        return base

    if kind == 'range':
        # 分级表：标签含「级/类」，且**值本身是界限值**（带比较符/范围符）。
        #
        # 两道闸都不能省：
        #   只查标签 → 会拿 `类别 | 脂肪/100g` 这种表头行出题
        #             （「类别的范围是多少」是废题）
        #   只查值   → 会把普通数值行当分级行
        if label in HEADER_WORDS:
            return None
        if not (RE_GRADE.search(label) or RE_GRADE.search(col)):
            return None
        if not RE_BOUNDARY.search(val):
            return None
        base['question'] = f'《{stem}》中，{label}的范围是多少？'
        base['required'] = {'range_text': val}
        base['eval_dimension'] = ['evidence_relevance']
        return base

    return None


def build(frag_path: str, audit_path: str) -> Dict[str, Any]:
    frags = json.loads(Path(frag_path).read_text(encoding='utf-8'))
    audit = json.loads(Path(audit_path).read_text(encoding='utf-8'))
    ok_locators = {r['locator'] for r in audit.get('rows') or [] if r.get('ok')}

    rows = [f for f in frags.get('fragments') or []
            if f.get('kind') == 'table_row']
    # 只用**审核通过 + 无质量标记**的行做 gold。
    # 有标记的行（label_only_no_value / merged_rows_suspected 等）语义不可靠，
    # 拿它当标准答案等于把缺陷固化成评测基线。
    usable = [f for f in rows
              if f.get('locator') in ok_locators
              and not (f.get('quality_flags') or [])
              and (f.get('values') or [])]

    # 同表所有可用行 locator，供"表级命中"判定
    table_rows: Dict[Tuple[str, str], List[str]] = {}
    for f in usable:
        key = (f.get('source_file'), f.get('region_id'))
        table_rows.setdefault(key, []).append(f['locator'])

    # 标签 → 出现过它的表（用于挡"泛标签"）。键用表身份，不用文件，
    # 否则两份指南各有一张同名表会被算成"两个不同表"。
    label_tables: Dict[str, set] = {}
    for f in usable:
        lab = _norm(f.get('label'))
        if lab:
            label_tables.setdefault(lab, set()).add(
                (f.get('source_file'), f.get('region_id')))
    too_generic = {lab for lab, tabs in label_tables.items()
                   if len(tabs) > MAX_LABEL_TABLES}

    # 稳定排序：按 locator 哈希，保证同一输入每次产出同一套题
    usable.sort(key=lambda f: _stable_key(f['locator']))

    items: List[Dict[str, Any]] = []
    per_type: Dict[str, int] = {}
    per_file_type: Dict[Tuple[str, str], int] = {}
    skipped: Dict[str, int] = {}

    for kind in ('unit', 'range', 'footnote', 'group'):
        for f in usable:
            if per_type.get(kind, 0) >= PER_TYPE_CAP.get(kind, 6):
                break
            fkey = (f.get('source_file') or '', kind)
            if per_file_type.get(fkey, 0) >= PER_FILE_TYPE_CAP:
                continue
            if _norm(f.get('label')) in too_generic:
                skipped[f'{kind}:generic_label'] = \
                    skipped.get(f'{kind}:generic_label', 0) + 1
                continue
            made = None
            for v in f.get('values') or []:
                if not _is_answer_value(v):
                    continue
                if kind == 'unit' and not _is_single_number(v):
                    continue
                cand = _make_question(kind, f, v)
                if cand:
                    made = cand
                    break
            if not made:
                skipped[kind] = skipped.get(kind, 0) + 1
                continue
            # **去掉文件名的版本**：模板题里带 `《成人肥胖食养指南》`，
            # 真实用户不会这么问。带文件名的版本会让"文件命中"虚高
            # （文件名本身就是一个极强的检索信号），所以两个版本都存。
            made['question_no_doc'] = _strip_doc_name(made['question'])
            key = (made['source_file'], made['table_id'])
            made['gold_table_fragments'] = sorted(table_rows.get(key, []))
            made['id'] = f'te-{kind}-{_stable_key(made["gold_locator"])[:8]}'
            made['type'] = kind
            items.append(made)
            per_type[kind] = per_type.get(kind, 0) + 1
            per_file_type[fkey] = per_file_type.get(fkey, 0) + 1

    # 去重口径：**(文件, 表, 类型)** 三元组只留一题。
    #
    # 为什么不是"一张表只留一题"：
    # 同一张表被 unit 题问过，不代表不能再被 footnote 题问 ——
    # 那是两个不同维度（量纲 vs 适用条件），不算重复。
    # 早先按表全局去重，把 group 类挤到只剩 1 题、range 类直接 0 题。
    # 同**类型**同表才是真重复（两题问同一个值）。
    seen_tables: set = set()
    deduped: List[Dict[str, Any]] = []
    dropped_same_table = 0
    for it in items:
        k = (it['source_file'], it['table_id'], it['type'])
        if k in seen_tables:
            dropped_same_table += 1
            continue
        seen_tables.add(k)
        deduped.append(it)

    return {
        'schema': SCHEMA,
        'source_fragments': frag_path,
        'source_audit': audit_path,
        'pool': {
            'row_fragments': len(rows),
            'audit_passed': len(ok_locators),
            'usable_rows': len(usable),
            'tables': len(table_rows),
        },
        'counts': {
            'items': len(deduped),
            'by_type': {k: sum(1 for i in deduped if i['type'] == k)
                        for k in ('unit', 'range', 'footnote', 'group')},
            'dropped_same_table': dropped_same_table,
            'skipped_no_fit': skipped,
        },
        'note': ('草稿题集：gold 绑 locator，不经过 md 标题。'
                 '所有条目 review_status=draft，需人工复核后才能当基线。'),
        'items': deduped,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description='生成表格专项评测集草稿')
    ap.add_argument('--fragments', required=True)
    ap.add_argument('--audit', required=True)
    ap.add_argument('--out', required=True)
    args = ap.parse_args()

    out_path = Path(args.out)
    if out_path.exists():
        print(f'输出已存在，拒绝覆盖：{out_path}', file=sys.stderr)
        return 2

    data = build(args.fragments, args.audit)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                        encoding='utf-8')

    c = data['counts']
    print(f"题数 {c['items']}：{c['by_type']}")
    print(f"候选池 {data['pool']['usable_rows']} 行 / {data['pool']['tables']} 表")
    print(f"同表重复丢弃 {c['dropped_same_table']}，无法成题 {c['skipped_no_fit']}")
    print(f'已写入：{out_path}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
