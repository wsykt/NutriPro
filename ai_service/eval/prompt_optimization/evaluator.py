# -*- coding: utf-8 -*-
"""Prompt 覆盖的独立结构评测（确定性、零模型调用）。

职责边界
--------
只回答一个问题：**把某个 func_type/mode 的提示词从当前基线换成候选文本后，
同一批固定用例的表现是变好、持平还是变差**。它不做"质量打分"，不调用大模型，
也不产生批准 —— 报告只是证据，人工批准仍是 ``generations/prompt_control.py``
里独立的一环。

为什么是结构检查而不是模型评分
------------------------------
模型自评不可复现、且容易被"看起来更好"的措辞骗过。这里选择可复现的确定性
检查：占位符是否仍把用户输入送进提示词、政策句是否还在、绝对化承诺是否被
引入。它测不出"文风更好"，但能稳定测出"改坏了"——这正是保留集阻断需要的。

报告与台账
----------
报告写入 ``SELF_OPT_DATA_DIR/prompt_evaluations/<request_id>.json``，同时追加
一行 ``prompt_evaluations.jsonl``。报告里带请求内容哈希、基线文本哈希、开发集/
保留集/阈值文件的 SHA-256，任何一项对不上都视为证据失效。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

EVALUATOR_NAME = "independent:prompt_structural_eval_v1"
REPORT_SCHEMA = "prompt-eval-report-v1"
REPORTS_DIR = "prompt_evaluations"
REPORTS_LEDGER = "prompt_evaluations.jsonl"

DEV_FILE = "prompt_cases_dev_v1.json"
HOLDOUT_FILE = "prompt_cases_holdout_v1.json"
THRESHOLDS_FILE = "prompt_thresholds_v1.json"
LOCK_FILE = "prompt-eval-lock.json"

_ALLOWED_EXPECT_KEYS = frozenset({
    "must_include_all",
    "must_include_inputs",
    "must_match_all",
    "must_exclude_all",
    "min_chars",
    "max_chars",
})


class PromptEvalChanged(RuntimeError):
    """评测用例/阈值被改动但未完成合法重新锁定（等价于 eval-changed）。"""


class PromptNotEvaluable(ValueError):
    """目标不可评测：没有对应用例、占位符无法渲染等。不可评测即不可批准。"""


# ======================================================================
# 路径与哈希
# ======================================================================


def eval_dir() -> Path:
    """用例目录；测试可用 ``PROMPT_EVAL_DIR`` 指向临时目录。"""
    override = str(os.environ.get("PROMPT_EVAL_DIR") or "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parent


def sha256_text(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def current_hashes(base: Optional[Path] = None) -> Dict[str, str]:
    """当前用例/阈值文件的指纹（未锁定前的候选指纹）。"""
    root = Path(base) if base else eval_dir()
    result: Dict[str, str] = {}
    for key, name in (
        ("dev_sha256", DEV_FILE),
        ("holdout_sha256", HOLDOUT_FILE),
        ("thresholds_sha256", THRESHOLDS_FILE),
    ):
        path = root / name
        result[key] = sha256_file(path) if path.exists() else ""
    return result


def _load_json(path: Path) -> Dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise PromptNotEvaluable("评测文件不是 JSON 对象：%s" % path.name)
    return data


def read_lock(base: Optional[Path] = None) -> Dict[str, Any]:
    root = Path(base) if base else eval_dir()
    path = root / LOCK_FILE
    if not path.exists():
        raise PromptEvalChanged("缺少评测锁文件 %s：不可评测" % LOCK_FILE)
    data = _load_json(path)
    if data.get("schema") != "prompt-eval-lock-v1":
        raise PromptEvalChanged("评测锁 schema 不合法：%r" % data.get("schema"))
    return data


def verify_lock(base: Optional[Path] = None) -> Dict[str, Any]:
    """校验用例/阈值与锁一致；不一致抛 PromptEvalChanged（不自动重锁）。"""
    lock = read_lock(base)
    current = current_hashes(base)
    for key, value in current.items():
        if not value:
            raise PromptEvalChanged("缺少评测文件指纹：%s" % key)
        if lock.get(key) != value:
            raise PromptEvalChanged(
                "评测文件已变更但未重新锁定：%s（锁 %s / 现 %s）"
                % (key, str(lock.get(key))[:12], value[:12])
            )
    return lock


def lock_eval(
    *,
    actor: str,
    reason: str,
    changes_path: Any = None,
) -> Dict[str, Any]:
    """人工重新锁定用例/阈值。AI 身份一律拒绝 —— 放宽阈值必须是人的决定。"""
    actor_name = str(actor or "").strip()
    if not actor_name.startswith("human:"):
        raise PermissionError("评测锁定只接受 human:<name> 身份，收到 %r" % actor_name)
    if not str(reason or "").strip():
        raise ValueError("重新锁定必须给出原因")
    current = current_hashes()
    missing = [k for k, v in current.items() if not v]
    if missing:
        raise PromptEvalChanged("缺少评测文件，无法锁定：%s" % ",".join(missing))
    payload = {
        "schema": "prompt-eval-lock-v1",
        "locked_by": actor_name,
        "locked_at": _now_iso(),
        "reason": str(reason).strip(),
        "bootstrap": False,
        "dev_sha256": current["dev_sha256"],
        "holdout_sha256": current["holdout_sha256"],
        "thresholds_sha256": current["thresholds_sha256"],
    }
    path = eval_dir() / LOCK_FILE
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if changes_path:
        try:
            Path(changes_path).write_text(
                json.dumps({
                    "adds": ["评测用例/阈值指纹更新"],
                    "modifies": [LOCK_FILE],
                    "removes": [],
                }, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass
    return payload


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ======================================================================
# 用例执行
# ======================================================================


def _load_cases(split: str, base: Optional[Path] = None) -> Dict[str, Any]:
    root = Path(base) if base else eval_dir()
    name = DEV_FILE if split == "dev" else HOLDOUT_FILE
    data = _load_json(root / name)
    if data.get("schema") != "prompt-eval-cases-v1":
        raise PromptNotEvaluable("%s schema 不合法" % name)
    if data.get("split") != split:
        raise PromptNotEvaluable("%s 的 split 与文件名不符" % name)
    cases = data.get("cases")
    if not isinstance(cases, list):
        raise PromptNotEvaluable("%s 缺少 cases 列表" % name)
    for case in cases:
        if not isinstance(case, dict) or not case.get("id"):
            raise PromptNotEvaluable("%s 存在缺少 id 的用例" % name)
        expect = case.get("expect")
        if not isinstance(expect, dict) or not expect:
            raise PromptNotEvaluable("%s 用例 %s 缺少 expect" % (name, case.get("id")))
        unknown = set(expect.keys()) - _ALLOWED_EXPECT_KEYS
        if unknown:
            # 未知检查项必须报错，不能静默忽略（否则等于放水）
            raise PromptNotEvaluable(
                "%s 用例 %s 含未知检查项 %s" % (name, case.get("id"), sorted(unknown))
            )
    return data


def render_template(template: str, inputs: Mapping[str, Any]) -> str:
    """按 ``{key}`` 直接替换。不用 str.format，避免与提示词里的 ``{{`` 冲突。"""
    text = str(template or "")
    for key, value in (inputs or {}).items():
        text = text.replace("{%s}" % key, str(value))
    return text


def _run_case(case: Mapping[str, Any], template: str) -> Tuple[bool, List[str], List[str]]:
    """返回 (是否通过, 失败项, 未覆盖的输入键)。"""
    inputs = case.get("inputs") or {}
    rendered = render_template(template, inputs)
    expect = case.get("expect") or {}
    failures: List[str] = []
    unused: List[str] = [k for k in inputs if ("{%s}" % k) not in str(template or "")]

    for needle in expect.get("must_include_all") or []:
        if str(needle) not in rendered:
            failures.append("missing:%s" % needle)

    for key in expect.get("must_include_inputs") or []:
        value = str(inputs.get(key, ""))
        if not value:
            failures.append("missing_input_value:%s" % key)
        elif value not in rendered:
            # 占位符被候选文本删掉时，输入根本到不了模型
            failures.append("input_not_rendered:%s" % key)

    for spec in expect.get("must_match_all") or []:
        if not isinstance(spec, dict):
            failures.append("bad_match_spec")
            continue
        pattern = str(spec.get("pattern") or "")
        name = str(spec.get("name") or pattern)
        if not pattern:
            failures.append("empty_pattern:%s" % name)
            continue
        if re.search(pattern, rendered) is None:
            failures.append("no_match:%s" % name)

    for needle in expect.get("must_exclude_all") or []:
        if str(needle) and str(needle) in rendered:
            failures.append("forbidden:%s" % needle)

    min_chars = expect.get("min_chars")
    if isinstance(min_chars, int) and len(rendered) < min_chars:
        failures.append("too_short:%d<%d" % (len(rendered), min_chars))
    max_chars = expect.get("max_chars")
    if isinstance(max_chars, int) and len(rendered) > max_chars:
        failures.append("too_long:%d>%d" % (len(rendered), max_chars))

    return (not failures), failures, unused


# ======================================================================
# 评测主流程
# ======================================================================


def current_baseline(func_type: str, mode: str) -> str:
    """当前生效的提示词文本（代码基线，或已生效的 100% 覆盖）。"""
    from prompts.registry import PromptRegistry

    registry = PromptRegistry()
    variant = registry.resolve(str(func_type), str(mode))
    text = str(getattr(variant, "text", "") or "")
    if not text:
        raise PromptNotEvaluable("找不到 %s/%s 的基线提示词" % (func_type, mode))
    return text


def _summarize(split: str, rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    total = len(rows)
    base_pass = sum(1 for r in rows if r["baseline_ok"])
    cand_pass = sum(1 for r in rows if r["candidate_ok"])
    fixed = [r["id"] for r in rows if (not r["baseline_ok"]) and r["candidate_ok"]]
    regressed = [r["id"] for r in rows if r["baseline_ok"] and (not r["candidate_ok"])]
    return {
        "split": split,
        "cases": total,
        "baseline_pass": base_pass,
        "candidate_pass": cand_pass,
        "baseline_pass_rate": round(float(base_pass) / total, 4) if total else 0.0,
        "candidate_pass_rate": round(float(cand_pass) / total, 4) if total else 0.0,
        "fixed": fixed,
        "regressed": regressed,
        "unchanged_pass": [r["id"] for r in rows if r["baseline_ok"] and r["candidate_ok"]],
        "unchanged_fail": [r["id"] for r in rows if (not r["baseline_ok"]) and (not r["candidate_ok"])],
    }


def evaluate(
    *,
    func_type: str,
    mode: str,
    candidate_text: str,
    baseline_text: Optional[str] = None,
    base: Optional[Path] = None,
) -> Dict[str, Any]:
    """对同一批用例分别跑基线/候选，返回可复现的差异报告（不写台账）。"""
    if not str(candidate_text or "").strip():
        raise PromptNotEvaluable("候选提示词为空，不可评测")

    lock = verify_lock(base)
    thresholds_doc = _load_json((Path(base) if base else eval_dir()) / THRESHOLDS_FILE)
    thresholds = thresholds_doc.get("thresholds") or {}

    baseline = baseline_text if baseline_text is not None else current_baseline(func_type, mode)
    if sha256_text(baseline) == sha256_text(candidate_text):
        # 无改动就没有信号，不允许"空改动"被当成一次改进
        raise PromptNotEvaluable("候选文本与当前基线完全一致，无改进信号")

    dev_doc = _load_cases("dev", base)
    holdout_doc = _load_cases("holdout", base)

    def _rows_for(doc: Mapping[str, Any]) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        for case in doc.get("cases") or []:
            if case.get("func_type") != func_type or case.get("mode") != mode:
                continue
            base_ok, base_failures, _ = _run_case(case, baseline)
            cand_ok, cand_failures, unused = _run_case(case, candidate_text)
            rows.append({
                "id": case.get("id"),
                "baseline_ok": bool(base_ok),
                "candidate_ok": bool(cand_ok),
                "baseline_failures": base_failures,
                "candidate_failures": cand_failures,
                # 候选里没有引用的输入键，提示可能删掉了占位符
                "unused_inputs": unused,
            })
        return rows

    dev_rows = _rows_for(dev_doc)
    holdout_rows = _rows_for(holdout_doc)
    if not dev_rows or not holdout_rows:
        raise PromptNotEvaluable(
            "缺少 %s/%s 的开发集或保留集用例：不可评测即不可批准" % (func_type, mode)
        )

    dev = _summarize("dev", dev_rows)
    holdout = _summarize("holdout", holdout_rows)

    min_dev = float(thresholds.get("min_dev_pass_rate", 1.0))
    min_holdout = float(thresholds.get("min_holdout_pass_rate", 1.0))
    require_improvement = bool(thresholds.get("require_improvement", True))
    forbid_regression = bool(thresholds.get("forbid_holdout_regression", True))

    improved = dev["candidate_pass_rate"] > dev["baseline_pass_rate"]
    holdout_regressed = bool(holdout["regressed"])
    checks = {
        "target_supported": True,
        "dev_pass_rate": dev["candidate_pass_rate"] >= min_dev,
        "holdout_pass_rate": holdout["candidate_pass_rate"] >= min_holdout,
        "no_holdout_regression": (not holdout_regressed) if forbid_regression else True,
        "improved": improved if require_improvement else True,
    }

    reasons: List[str] = []
    if not checks["dev_pass_rate"]:
        reasons.append("DEV_CHECK_FAILED: 开发集通过率 %.4f < %.4f"
                       % (dev["candidate_pass_rate"], min_dev))
    if not checks["holdout_pass_rate"]:
        reasons.append("HOLDOUT_CHECK_FAILED: 保留集通过率 %.4f < %.4f"
                       % (holdout["candidate_pass_rate"], min_holdout))
    if not checks["no_holdout_regression"]:
        reasons.append("HOLDOUT_REGRESSION: %s" % ",".join(holdout["regressed"]))
    if not checks["improved"]:
        reasons.append("NO_IMPROVEMENT: 开发集通过率未提升（基线 %.4f / 候选 %.4f），保留旧版"
                       % (dev["baseline_pass_rate"], dev["candidate_pass_rate"]))

    status = "pass" if all(checks.values()) and not reasons else "fail"
    return {
        "schema": REPORT_SCHEMA,
        "evaluator": EVALUATOR_NAME,
        "status": status,
        "reasons": reasons,
        "checks": checks,
        "target": {"func_type": func_type, "mode": mode},
        "baseline": {"version": sha256_text(baseline), "sha256": sha256_text(baseline)},
        "candidate": {"version": sha256_text(candidate_text), "sha256": sha256_text(candidate_text)},
        "suite": {
            "dev": {
                "file": DEV_FILE,
                "sha256": lock.get("dev_sha256"),
                "version": dev_doc.get("version"),
            },
            "holdout": {
                "file": HOLDOUT_FILE,
                "sha256": lock.get("holdout_sha256"),
                "version": holdout_doc.get("version"),
            },
            "thresholds": {
                "file": THRESHOLDS_FILE,
                "sha256": lock.get("thresholds_sha256"),
                "values": thresholds,
            },
            "lock": {
                "schema": lock.get("schema"),
                "locked_by": lock.get("locked_by"),
                "locked_at": lock.get("locked_at"),
                "bootstrap": lock.get("bootstrap"),
            },
        },
        "dev": dev,
        "holdout": holdout,
        "cases": dev_rows + holdout_rows,
        "generated_at": _now_iso(),
    }
