# -*- coding: utf-8 -*-
"""意图与记忆评测集（AI 原生能力的回归门禁）。

为什么需要它
------------
能力路由（dispatcher）、语音意图、记忆抽取三者都是**规则驱动**的：
改一个场景词、调一条抽取正则，都可能悄悄改变大量真实句子的走向
（2026-10-14 就发生过：weekly 场景词含"本周"，把"帮我订本周降糖午餐"
抢成周报）。单测盯的是函数，盯不住"一批真实句子整体是否还判对"——
这就是评测集的位置：它盯**行为分布**。

与 eval/ 下生成质量评测的分工
------------------------------
- ``eval/runner.py``：量"回答好不好"（覆盖率/禁止项/合格率）；
- 本文件：量"该走哪个能力 / 该记什么记忆"（意图与记忆的判定准确率）。

用法::

    python -m eval.intent_runner               # 全部用例
    python -m eval.intent_runner --only intent  # 只看意图
    python -m eval.intent_runner --json        # 机器可读输出

判定口径：**只用规则层**（``dispatch(allow_local=False)``），不调本地模型 ——
门禁必须确定性、可离线、秒级；本地模型判定属"兜底增益"，不稳定，
不适合做门禁基线（它会让门禁时红时绿，久了就没人看了）。
"""

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Tuple

SERVICE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATASETS = os.path.join(SERVICE_ROOT, "eval", "datasets")

# 门禁阈值：规则层判定是确定性的，意图必须 100%；
# 记忆抽取允许 1 条容错是给"规则边界模糊句"留余地（如口语化禁忌）。
THRESHOLDS = {"intent": 1.0, "memory": 0.95}


def _load(name: str) -> List[Dict[str, Any]]:
    path = os.path.join(DATASETS, name)
    if not os.path.exists(path):
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("//"):
                out.append(json.loads(line))
    return out


def run_intent() -> Tuple[int, int, List[Dict[str, Any]]]:
    from agent.dispatcher import dispatch
    cases = _load("intent_cases.jsonl")
    ok = 0
    misses = []
    for c in cases:
        text = c.get("text", "")
        expect = c.get("expect", "qa")
        d = dispatch(text, allow_local=False)
        actual = d.capability if d.mode == "capability" else "qa"
        if actual == expect:
            ok += 1
            continue
        # ``arbitrated``：这类句子规则层命中但被**问句形态降级**，
        # 生产环境会进②由本地模型裁决（本门禁不调模型，故无法复现）。
        # 门禁只要求它**不误判成别的能力**（降级为 qa 可接受）——
        # 误判成别的能力才是真事故（"怎么吃"被判成周报那种）。
        if c.get("arbitrated") and actual == "qa":
            ok += 1
            continue
        misses.append({"text": text, "expect": expect, "actual": actual,
                       "source": d.source, "reason": c.get("note", "")})
    return ok, len(cases), misses


def run_memory() -> Tuple[int, int, List[Dict[str, Any]]]:
    from memory.extractor import detect_revocations, extract
    cases = _load("memory_cases.jsonl")
    ok = 0
    misses = []
    for c in cases:
        text = c.get("text", "")
        if c.get("kind") == "revoke":
            kws, clear_all = detect_revocations(text)
            hit = bool(clear_all) or bool(kws)
            expect_hit = bool(c.get("expect_revoke", True))
            if hit == expect_hit:
                ok += 1
            else:
                misses.append({"text": text, "expect": f"revoke={expect_hit}",
                               "actual": f"revoke={hit}", "note": c.get("note", "")})
            continue
        kinds = {i["kind"] for i in extract(text)}
        expect = set(c.get("expect_kinds", []))
        if kinds == expect:
            ok += 1
        else:
            misses.append({"text": text, "expect": sorted(expect),
                           "actual": sorted(kinds), "note": c.get("note", "")})
    return ok, len(cases), misses


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="意图/记忆评测集")
    ap.add_argument("--only", choices=["intent", "memory"], default=None)
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    args = ap.parse_args(argv)

    results: Dict[str, Dict[str, Any]] = {}
    failed = False
    for suite, runner in (("intent", run_intent), ("memory", run_memory)):
        if args.only and args.only != suite:
            continue
        passed, total, misses = runner()
        rate = (passed / total) if total else 1.0
        need = THRESHOLDS.get(suite, 1.0)
        ok = rate >= need
        failed = failed or not ok
        results[suite] = {"passed": passed, "total": total, "rate": rate,
                          "threshold": need, "ok": ok, "misses": misses}
        if not args.json:
            print(f"[{suite}] {passed}/{total} = {rate:.1%} "
                  f"(门禁 ≥{need:.0%}) {'✓' if ok else '✗'}")
            for m in misses[:10]:
                print(f"    ✗ {m['text'][:40]!r} 期望={m['expect']} 实际={m['actual']}"
                      f"{(' · ' + m.get('note', '')) if m.get('note') else ''}")

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        print("\n评测集门禁：" + ("通过" if not failed else "未通过（上面列出的用例即为回归点）"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
