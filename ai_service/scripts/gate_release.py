# -*- coding: utf-8 -*-
"""release 门槛判定：不达标就保持 shadow（docs/99 N9）。

为什么门槛要写死在代码里
----------------------
docs/99 N9：「不达**预先确定**门槛则保持影子状态，不以反复调参后的开发集成绩自动发布」。

门槛如果能在命令行随便传，那它就不是门槛，是"事后找一个能过的数"。
所以默认门槛是**常量**（`DEFAULT_GATE`），要改必须改代码并留下变更记录；
命令行只能**收紧**（`--strict`），不能放宽。

判什么
------
| 项 | 为什么是门槛 |
|---|---|
| 样本量 | 34 题的 95% CI 宽约 20pp，太小的话"提升"和"噪音"分不开 |
| 完整率 | 主指标 |
| 错表 / 补错文件 | 给错来源比不给更糟 |
| 错行 | 同一张表给错行，用户很难发现 |
| token/题 | 获益必须伴随成本一起报，不能只说"更准了" |
| 相对基线的新增错误 | 变好 3 题、变坏 2 题不是"提升"，是"换了一批错" |

不做的事
--------
- 不判"答案对不对"（没有 gold 答案执行，只有 locator）
- 不判"医学是否通过"（那需要专业审核）
- 不自动改 release 状态（只输出建议，改状态要人执行）

用法
----
    python scripts/gate_release.py --run <评测结果.json> --baseline <基线.json> \
        --out gate.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# ============================================================
# 预先确定的门槛。**改这里必须写进变更记录**，否则就是事后调参。
# 数值来源：docs/84 的 CI 宽度测算 + docs/96 的 33 题保留集基线。
# ============================================================
DEFAULT_GATE: Dict[str, Any] = {
    # 样本量：34 题时 95% CI 宽约 ±20pp；低于 30 题不做"提升"结论
    'min_questions': 30,
    # 主指标
    'min_complete_rate': 0.75,
    # 给错来源比不给更糟，必须为 0
    'max_wrong_table': 0.0,
    'max_unit_from_wrong_file': 0.0,
    # 同表错行用户难发现，留一点余量但不许超过 10%
    'max_wrong_row': 0.10,
    # 成本：获益要伴随成本一起报
    'max_token_per_question': 400,
    # 相对基线：不能"换一批错"冒充提升
    'max_newly_wrong_file': 0,
}

# `--strict` 只能收紧，不能放宽 —— 所以只允许这几个键
STRICTENABLE = ('min_questions', 'min_complete_rate', 'max_token_per_question')


def _pct(v: Any) -> float:
    return float(v or 0.0)


def evaluate(run: Dict[str, Any], baseline: Dict[str, Any] | None,
             gate: Dict[str, Any]) -> Dict[str, Any]:
    s = run.get('summary') or {}
    rows = run.get('rows') or []
    n = len(rows)
    tokens = [u.get('tokens', 0) for r in rows for u in (r.get('unit_records') or [])]
    tok_per_q = (sum(tokens) / n) if n else 0.0

    checks: List[Dict[str, Any]] = []

    def add(name: str, actual: Any, limit: Any, ok: bool, note: str = '') -> None:
        checks.append({'name': name, 'actual': actual, 'limit': limit,
                       'ok': bool(ok), 'note': note})

    add('样本量', n, f'≥{gate["min_questions"]}', n >= gate['min_questions'],
        '低于此不做"提升"结论')
    add('完整率', round(_pct(s.get('complete')), 4), f'≥{gate["min_complete_rate"]}',
        _pct(s.get('complete')) >= gate['min_complete_rate'])
    add('错表率', round(_pct(s.get('wrong_table')), 4), f'≤{gate["max_wrong_table"]}',
        _pct(s.get('wrong_table')) <= gate['max_wrong_table'], '给错来源比不给更糟')
    add('补错文件率', round(_pct(s.get('unit_from_wrong_file')), 4),
        f'≤{gate["max_unit_from_wrong_file"]}',
        _pct(s.get('unit_from_wrong_file')) <= gate['max_unit_from_wrong_file'])
    add('错行率', round(_pct(s.get('wrong_row')), 4), f'≤{gate["max_wrong_row"]}',
        _pct(s.get('wrong_row')) <= gate['max_wrong_row'])
    add('token/题', round(tok_per_q, 1), f'≤{gate["max_token_per_question"]}',
        tok_per_q <= gate['max_token_per_question'], '获益要伴随成本一起报')

    # 相对基线：新增错误数
    newly_wrong = None
    if baseline:
        b = {r['id']: r for r in (baseline.get('rows') or [])}
        newly_wrong = 0
        for r in rows:
            old = b.get(r['id'])
            if not old:
                continue
            was_ok = old.get('verdict') == 'complete'
            now_bad = r.get('verdict') in ('wrong_table', 'unit_from_wrong_file')
            if was_ok and now_bad:
                newly_wrong += 1
        add('新增错来源', newly_wrong, f'≤{gate["max_newly_wrong_file"]}',
            newly_wrong <= gate['max_newly_wrong_file'],
            '变好 N 题、变坏 M 题不是提升，是换了一批错')

    failed = [c for c in checks if not c['ok']]
    return {
        'schema': 'release-gate-v1',
        'passed': not failed,
        'n_questions': n,
        'gate': gate,
        'checks': checks,
        'failed': [c['name'] for c in failed],
        # 结论只到"能不能从 shadow 往上走"，不碰正式状态
        'recommendation': ('允许进入 candidate（仍需人工审核后才能 active）'
                           if not failed else '保持 shadow，不得晋级'),
        'note': ('门槛是预先确定的常量，`--strict` 只能收紧不能放宽。'
                 '**本脚本不改 release 状态** —— 只输出建议，改状态要人执行。'
                 '门槛不含"答案是否正确"，那需要人工/专业审核。'),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description='release 门槛判定（不达标保持 shadow）')
    ap.add_argument('--run', required=True)
    ap.add_argument('--baseline', default='')
    ap.add_argument('--strict', default='',
                    help='收紧门槛，如 "min_complete_rate=0.85,max_wrong_row=0.05"')
    ap.add_argument('--out', default='')
    args = ap.parse_args()

    gate = dict(DEFAULT_GATE)
    if args.strict:
        for part in args.strict.split(','):
            k, _, v = part.partition('=')
            k, v = k.strip(), v.strip()
            if k not in STRICTENABLE:
                print(f'拒绝：`{k}` 不在可收紧列表 {STRICTENABLE} 里', file=sys.stderr)
                return 2
            new = float(v)
            # 只能收紧：下限类往上调、上限类往下调
            if k.startswith('max_'):
                gate[k] = min(float(gate[k]), new)
            else:
                gate[k] = max(float(gate[k]), new)

    run = json.loads(Path(args.run).read_text(encoding='utf-8'))
    baseline = (json.loads(Path(args.baseline).read_text(encoding='utf-8'))
                if args.baseline else None)
    r = evaluate(run, baseline, gate)

    print(f"{'通过' if r['passed'] else '不通过'} —— {r['recommendation']}")
    for c in r['checks']:
        mark = '✓' if c['ok'] else '✗'
        print(f"  {mark} {c['name']:<10} 实际 {c['actual']!s:<10} 门槛 {c['limit']}")
    if args.out:
        Path(args.out).write_text(json.dumps(r, ensure_ascii=False, indent=2),
                                  encoding='utf-8')
        print(f'已写入：{args.out}')
    return 0 if r['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
