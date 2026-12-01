# -*- coding: utf-8 -*-
"""两次评测的**配对比较**：差值、置信区间、显著性、逐题翻转明细。

为什么需要它
------------
docs/84 的结论是「现在做召回优化无法验证效果」：31 题切成 dev/test，
test 只有 13 题，两折之间差 12 个百分点 —— **方差大于任何改动的效应**。

但"分折"只是控制过拟合的一种手段。如果两套配置是在**同一批题**上跑的，
就可以做配对比较：只看"这题从失败变成功"和"从成功变失败"的数量，
噪声会大幅抵消。31 题也能看出方向，只是置信区间宽。

本脚本给三样东西
----------------
1. **差值 + 配对 bootstrap 95% CI**（重采样题目，不是重采样预测）
2. **McNemar 精确检验**（二分类配对，看翻转是否对称）
3. **翻转明细**（哪些题变好/变坏，附 gold 文件排名和失败原因）

判读规则（写死在这里，避免每次自我说服）
--------------------------------------
- CI 跨 0 → 当作没变化，不采信
- 变好 n 题、变坏 m 题，若 n+m < 5 → 样本太小，只记录不结论
- 变坏 > 变好 → 不管总指标涨没涨，都不采用（健康场景错证据比缺证据更危险）

用法
----
    python scripts/compare_runs.py --base a.json --new b.json [--metric complete]
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

# 只比较这些指标（都是 0/1 的逐题判定）
BOOL_METRICS = {
    'complete': lambda r: r['verdict'] == 'complete',
    'evidence_hit': lambda r: bool(r['evidence_hit']),
    'file_hit': lambda r: bool(r['file_hit']),
    'unit_from_wrong_file': lambda r: bool(r['unit_from_wrong_file']),
}
RATE_METRICS = {
    'complete': lambda r: r['verdict'] == 'complete',
    'evidence_hit': lambda r: bool(r['evidence_hit']),
    'file_hit': lambda r: bool(r['file_hit']),
    'no_source_routed': lambda r: r['verdict'] == 'no_source_routed',
    'channel_blocked': lambda r: r['verdict'] == 'channel_blocked',
    'wrong_row': lambda r: r['verdict'] == 'wrong_row',
    'wrong_table': lambda r: r['verdict'] == 'wrong_table',
    'unit_from_wrong_file': lambda r: bool(r['unit_from_wrong_file']),
}

# 每个指标的**方向**。没有这个，"补错文件 9.7%→0%" 会被打印成 `0好/3坏`
# —— 把"错误率下降"说成"变坏了 3 题"。docs/91 §5.3 抓到的就是这个。
METRIC_DIRECTION = {
    'complete': 'higher',
    'evidence_hit': 'higher',
    'file_hit': 'higher',
    'no_source_routed': 'lower',
    'channel_blocked': 'lower',
    'wrong_row': 'lower',
    'wrong_table': 'lower',
    'unit_from_wrong_file': 'lower',
}

# 判定"两次跑的是不是同一批题"要比对的字段。
# 只对 id 会漏掉"题被改了但 id 没变"，docs/91 §5.3 的反例就是这么过的。
IDENTITY_FIELDS = ('query', 'gold_locator')


def _index(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """按 id 建索引。**重复 id 直接抛** —— 后者会静默覆盖前者。"""
    out: Dict[str, Dict[str, Any]] = {}
    dup: List[str] = []
    for r in rows:
        if r['id'] in out:
            dup.append(r['id'])
        out[r['id']] = r
    if dup:
        raise ValueError(f'结果里有重复 id（{len(dup)} 个）：{sorted(set(dup))[:5]}')
    return out


def _norm_required(req: Any) -> str:
    import json as _json
    return _json.dumps(req or {}, ensure_ascii=False, sort_keys=True)


def _mixed_sources(r: Dict[str, Any]) -> bool:
    """**至少一个**证据单元来自非 gold 文件。

    旧指标 `unit_from_wrong_file` 只在"全部非 gold"时为真，
    所以"gold 一条 + 另一份同名表一条"这种混入它看不到（docs/91 §四）。
    值相同不等于证据等价：人群、版本、基准、脚注都可能不同。
    """
    ps = r.get('unit_source_paths') or []
    gp = (r.get('routing') or {}).get('gold_path')
    if not gp or not ps:
        return False
    return any(p != gp for p in ps)


def _rate(rows: List[Dict[str, Any]], pred) -> float:
    if not rows:
        return 0.0
    return sum(1 for r in rows if pred(r)) / len(rows)


def _paired_bootstrap(base: List[Dict[str, Any]], new: List[Dict[str, Any]],
                      pred, iters: int = 5000, seed: int = 20261031
                      ) -> Tuple[float, float, float]:
    """重采样**题目**，返回 (差值, 下界, 上界)。

    差值定义为 new - base（正 = 变好）。
    """
    n = len(base)
    if n == 0:
        return 0.0, 0.0, 0.0
    diffs = [int(pred(b)) - int(pred(a)) for a, b in zip(base, new)]
    point = sum(diffs) / n
    rng = random.Random(seed)
    stats = []
    for _ in range(iters):
        s = 0
        for _ in range(n):
            s += diffs[rng.randrange(n)]
        stats.append(s / n)
    stats.sort()
    lo = stats[int(0.025 * len(stats))]
    hi = stats[int(0.975 * len(stats)) - 1]
    return point, lo, hi


def _mcnemar_exact(n01: int, n10: int) -> float:
    """McNemar 精确检验（二项分布双侧）。n01 = base 对 new 错。"""
    n = n01 + n10
    if n == 0:
        return 1.0
    # 双侧 p = 2 * P(X <= min(n01,n10)), X ~ B(n, 0.5)，截断到 1
    k = min(n01, n10)
    p = sum(math.comb(n, i) for i in range(k + 1)) / (2 ** n)
    return min(1.0, 2 * p)


def compare(base_path: str, new_path: str) -> Dict[str, Any]:
    b = json.loads(Path(base_path).read_text(encoding='utf-8'))
    n = json.loads(Path(new_path).read_text(encoding='utf-8'))
    bi, ni = _index(b['rows']), _index(n['rows'])

    # 只在两边都有的题上比较 —— 缺题必须报出来，不能悄悄取交集
    only_b = sorted(set(bi) - set(ni))
    only_n = sorted(set(ni) - set(bi))
    common = [k for k in bi if k in ni]

    rows_b = [bi[k] for k in common]
    rows_n = [ni[k] for k in common]

    # **前置校验**：只对 id 不够。docs/91 §5.3 的反例是"保留 id、改 query 与
    # gold_locator"，那样 compare() 照样接受 34 题配对，差值全无意义。
    mismatch: List[Dict[str, Any]] = []
    for k in common:
        for f in IDENTITY_FIELDS:
            if (bi[k].get(f) or '') != (ni[k].get(f) or ''):
                mismatch.append({'id': k, 'field': f,
                                 'base': bi[k].get(f), 'new': ni[k].get(f)})
        if _norm_required(bi[k].get('required')) != _norm_required(
                ni[k].get('required')):
            mismatch.append({'id': k, 'field': 'required',
                             'base': bi[k].get('required'),
                             'new': ni[k].get('required')})

    checks = {
        'same_eval_set': (b.get('eval_set') or '') == (n.get('eval_set') or ''),
        # 片段不同不是"不可比"，而是"输入变了" —— 要单独标注，不能混在结论里
        'same_fragments': (b.get('fragments') or '') == (n.get('fragments') or ''),
        'question_mismatch': mismatch,
        'only_in_base': len(only_b), 'only_in_new': len(only_n),
    }
    # 题目内容被改过、或者两边题数不同 → 不做推断，只输出诊断
    comparable = not mismatch and not only_b and not only_n

    out: Dict[str, Any] = {
        'base': base_path, 'new': new_path,
        'n_common': len(common),
        'only_in_base': only_b, 'only_in_new': only_n,
        'checks': checks, 'comparable': comparable,
        'metrics': {}, 'flips': {},
    }

    for name, pred in RATE_METRICS.items():
        rb = _rate(rows_b, pred)
        rn = _rate(rows_n, pred)
        out['metrics'][name] = {
            'base': round(rb, 4), 'new': round(rn, 4),
            'delta_pp': round((rn - rb) * 100, 2),
            'direction': METRIC_DIRECTION.get(name, 'higher'),
        }

    for name, pred in BOOL_METRICS.items():
        d, lo, hi = _paired_bootstrap(rows_b, rows_n, pred)
        n01 = sum(1 for a, c in zip(rows_b, rows_n) if pred(a) and not pred(c))
        n10 = sum(1 for a, c in zip(rows_b, rows_n) if not pred(a) and pred(c))
        direction = METRIC_DIRECTION.get(name, 'higher')
        # 方向校准：`unit_from_wrong_file` 从 True→False 是**变好**，
        # 直接按布尔翻转打印会写成"0 好 / 3 坏"，把改进说成退步。
        good, bad = (n10, n01) if direction == 'higher' else (n01, n10)
        out['metrics'][name].update({
            'delta_pp': round(d * 100, 2),
            'ci95_pp': [round(lo * 100, 2), round(hi * 100, 2)],
            'signif': comparable and not (lo <= 0 <= hi),
            # 原始布尔翻转（False→True / True→False）与方向校准后的好坏分开留
            'raw_flip': {'false_to_true': n10, 'true_to_false': n01},
            'better': good, 'worse': bad,
            'mcnemar_p': round(_mcnemar_exact(n01, n10), 4),
            # 翻转总数 < 5 时 McNemar 没有判别力（脚本判读规则第 3 条），
            # 写进结果，避免下一轮又只挑 bootstrap 说话
            'flips_enough': (n01 + n10) >= 5,
        })

    # 逐题翻转（以 complete 为准，附上 base 的失败原因）
    better, worse = [], []
    for k, a, c in zip(common, rows_b, rows_n):
        ca, cn = a['verdict'] == 'complete', c['verdict'] == 'complete'
        if ca == cn:
            continue
        rec = {
            'id': k, 'type': a['type'], 'query': a.get('query'),
            'gold_path': (a.get('routing') or {}).get('gold_path'),
            'base_verdict': a['verdict'], 'new_verdict': c['verdict'],
            'base_reason': a.get('supplement_reason'),
            'new_reason': c.get('supplement_reason'),
            'new_unit_paths': c.get('unit_source_paths'),
        }
        (worse if ca else better).append(rec)
    out['flips'] = {'better': better, 'worse': worse}

    # 补错文件的变化也要逐题看：总率下降不代表没有新引入的错
    newly_wrong_file = [
        {'id': k, 'type': a['type'], 'query': a.get('query'),
         'unit_source_paths': c.get('unit_source_paths'),
         'gold_path': (a.get('routing') or {}).get('gold_path')}
        for k, a, c in zip(common, rows_b, rows_n)
        if not a['unit_from_wrong_file'] and c['unit_from_wrong_file']]
    out['flips']['newly_wrong_file'] = newly_wrong_file

    # 混入非 gold 来源（旧指标只看"是否全部非 gold"，会漏掉混入）
    mixed = [k for k, c in zip(common, rows_n)
             if _mixed_sources(c)]
    out['mixed_sources'] = {
        'n': len(mixed), 'ids': mixed,
        'note': ('至少一个证据单元来自非 gold 文件。旧指标 unit_from_wrong_file '
                 '只统计"全部非 gold"，不覆盖混入。值相同不等于证据等价 —— '
                 '人群/版本/基准/脚注都要核对。'),
    }
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description='两次评测的配对比较')
    ap.add_argument('--base', required=True)
    ap.add_argument('--new', required=True)
    ap.add_argument('--out')
    args = ap.parse_args()

    r = compare(args.base, args.new)
    if args.out:
        Path(args.out).write_text(json.dumps(r, ensure_ascii=False, indent=2),
                                  encoding='utf-8')

    print(f"配对题数 {r['n_common']}"
          f"（base 独有 {len(r['only_in_base'])}，new 独有 {len(r['only_in_new'])}）")
    if r['only_in_base'] or r['only_in_new']:
        print('  ** 题集不一致，差值不可直接比较 **')
    print(f"{'指标':<22}{'base':>8}{'new':>8}{'Δpp':>8}{'95%CI':>18}{'翻转':>10}")
    for k, v in r['metrics'].items():
        ci = v.get('ci95_pp')
        ci_s = f"[{ci[0]:+.1f},{ci[1]:+.1f}]" if ci else ''
        flip = (f"{v['better']}好/{v['worse']}坏"
                if 'better' in v else '')
        star = '*' if v.get('signif') else ' '
        print(f"{k:<22}{v['base']:>8.1%}{v['new']:>8.1%}"
              f"{v['delta_pp']:>+8.1f}{ci_s:>18}{flip:>10}{star}")
    print()
    print(f"完整率翻转：变好 {len(r['flips']['better'])}，"
          f"变坏 {len(r['flips']['worse'])}，"
          f"新增补错文件 {len(r['flips']['newly_wrong_file'])}")
    for tag in ('better', 'worse'):
        for f in r['flips'][tag]:
            print(f"  [{tag:6s}] {f['id']} {f['type']:8s} "
                  f"{f['base_verdict']}→{f['new_verdict']}  {f['query']}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
