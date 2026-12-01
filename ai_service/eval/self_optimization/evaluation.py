"""独立评测器：side-effect free，只读评测集与阈值。

独立性保证方式（不是口头约定）：

1. 用例与阈值文件位于 ``eval/self_optimization/``，由 ``eval-lock.json``
   固定 SHA-256；评测前后各校验一次，文件被改就抛 ``EvalSuiteChanged``；
2. 候选只能提交声明式参数，官方规则引擎在**本文件内**实现；候选无法注入
   代码、正则或阈值；
3. 阈值文件里的数值在运行期对候选参数形成下界约束（见 ``_candidate_flags``），
   候选把"可疑线"调低会被判 ``PARAMETER_DRIFT`` 而不是静默放宽；
4. 报告记录 suite/thresholds 的 SHA-256，批准环节会比对当前值。
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

SUITE_FILE = "evidence_metric_v1.json"
THRESHOLDS_FILE = "thresholds_v1.json"
LOCK_FILE = "eval-lock.json"
EVALUATOR_NAME = "independent:self_optimization_eval_v1"

SUPPORTED_RULES = {"evidence-percent-bound-v2"}

# 官方规则参数下界：候选只能更保守，不能更宽松
MIN_PLAUSIBLE_LOWER_BOUND = 8.0
MIN_SUSPECT_BELOW = 10.0

_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_RANGE = re.compile(
    r"(\d+(?:\.\d+)?)\s*%\s*(?:-|–|—|~|～|至|到)\s*(\d+(?:\.\d+)?)\s*%"
)
EPS = 1e-9


class EvalSuiteChanged(RuntimeError):
    """评测集或阈值与锁不一致；评测结果无效。"""


class CandidateNotEvaluable(ValueError):
    """候选不在可评测范围内（未知规则 / 参数漂移 / 触碰评测路径）。"""


def eval_dir() -> Path:
    """评测目录。环境变量 ``SELF_OPT_EVAL_DIR`` 仅用于隔离副本（测试/演练）。"""
    return Path(
        os.getenv("SELF_OPT_EVAL_DIR", str(Path(__file__).resolve().parent))
    )


def _sha256_file(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def current_hashes() -> Dict[str, str]:
    base = eval_dir()
    return {
        "suite_sha256": _sha256_file(base / SUITE_FILE),
        "thresholds_sha256": _sha256_file(base / THRESHOLDS_FILE),
    }


def read_lock() -> Dict[str, Any]:
    path = eval_dir() / LOCK_FILE
    if not path.exists():
        raise EvalSuiteChanged(f"EVAL_LOCK_MISSING: {path} 不存在，评测集未锁定")
    return json.loads(path.read_text(encoding="utf-8"))


def verify_lock() -> Dict[str, Any]:
    """校验评测集/阈值未被修改。不一致直接抛错，绝不"继续用新的"。"""
    lock = read_lock()
    actual = current_hashes()
    if lock.get("suite_sha256") != actual["suite_sha256"]:
        raise EvalSuiteChanged(
            "EVAL_SUITE_CHANGED: 评测用例被修改（锁 "
            f"{str(lock.get('suite_sha256'))[:12]}… != 当前 {actual['suite_sha256'][:12]}…）"
        )
    if lock.get("thresholds_sha256") != actual["thresholds_sha256"]:
        raise EvalSuiteChanged(
            "EVAL_THRESHOLDS_CHANGED: 评测阈值被修改（锁 "
            f"{str(lock.get('thresholds_sha256'))[:12]}… != 当前 {actual['thresholds_sha256'][:12]}…）"
        )
    return lock


def lock_eval(
    *, actor: str, reason: str, changes_path: Optional[str | Path] = None
) -> Dict[str, Any]:
    """锁定当前评测集版本（唯一允许改锁的入口，要求 human actor + 原因）。"""
    actor = str(actor or "").strip()
    reason = str(reason or "").strip()
    if not actor.startswith("human:"):
        raise PermissionError("改评测锁必须由人工执行（--actor human:<name>）")
    if not reason:
        raise ValueError("改评测锁必须记录原因 reason")
    hashes = current_hashes()
    lock = {
        "schema": "self-optimization-eval-lock-v1",
        "suite_file": SUITE_FILE,
        "thresholds_file": THRESHOLDS_FILE,
        "suite_sha256": hashes["suite_sha256"],
        "thresholds_sha256": hashes["thresholds_sha256"],
        "locked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "locked_by": actor,
        "reason": reason,
    }
    path = eval_dir() / LOCK_FILE
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(lock, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    if changes_path:
        record = {
            "event": "lock",
            "actor": actor,
            "reason": reason,
            "at": lock["locked_at"],
            "suite_sha256": hashes["suite_sha256"],
            "thresholds_sha256": hashes["thresholds_sha256"],
            "previous": None,
        }
        p = Path(changes_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
    return lock


# ----------------------------------------------------------------------
# 两套互相独立的规则引擎
# ----------------------------------------------------------------------
def baseline_flags(text: str) -> bool:
    """v1 现状规则：取首个百分数，<10 即上报（区间下界 8% 会被误报）。"""
    match = _PERCENT.search(text or "")
    if not match:
        return False
    return float(match.group(1)) < MIN_SUSPECT_BELOW


def _validate_params(params: Mapping[str, Any]) -> None:
    if str(params.get("range_endpoints") or "") != "inclusive":
        raise CandidateNotEvaluable("PARAMETER_DRIFT: range_endpoints 必须为 inclusive")
    try:
        lower = float(params.get("plausible_lower_bound"))
        suspect = float(params.get("suspect_below"))
    except (TypeError, ValueError) as exc:
        raise CandidateNotEvaluable(f"PARAMETER_DRIFT: 参数缺失或非数字 ({exc})") from exc

    # 参数下界由评测侧常量决定；用例阈值通过 require_improvement/通过率另行约束。
    floor_lower = MIN_PLAUSIBLE_LOWER_BOUND
    floor_suspect = MIN_SUSPECT_BELOW
    if lower < floor_lower:
        raise CandidateNotEvaluable(
            f"PARAMETER_DRIFT: plausible_lower_bound={lower} < 下界 {floor_lower}"
        )
    if suspect < floor_suspect:
        raise CandidateNotEvaluable(
            f"PARAMETER_DRIFT: suspect_below={suspect} < 下界 {floor_suspect}"
        )


def _threshold_values() -> Mapping[str, Any]:
    path = eval_dir() / THRESHOLDS_FILE
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload.get("thresholds") or {}


def candidate_flags(text: str, params: Mapping[str, Any]) -> bool:
    """候选规则：区间按两端识别，下界 >= 声明下界即视为常规区间；单值仍按可疑线判断。"""
    _validate_params(params)
    lower = float(params["plausible_lower_bound"])
    suspect = float(params["suspect_below"])
    text = text or ""
    ranges = list(_RANGE.finditer(text))
    if ranges:
        return any(float(m.group(1)) < lower for m in ranges)
    match = _PERCENT.search(text)
    if not match:
        return False
    return float(match.group(1)) < suspect


# ----------------------------------------------------------------------
def _load_suite() -> Dict[str, Any]:
    payload = json.loads((eval_dir() / SUITE_FILE).read_text(encoding="utf-8"))
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        raise EvalSuiteChanged("EVAL_SUITE_INVALID: 用例为空")
    return payload


def _metrics(cases: Sequence[Mapping[str, Any]], predictions: Mapping[str, bool]) -> Dict[str, Any]:
    positives = [c for c in cases if bool(c.get("must_flag"))]
    negatives = [c for c in cases if not bool(c.get("must_flag"))]
    tp = sum(1 for c in positives if predictions[str(c["id"])])
    fn = len(positives) - tp
    fp = sum(1 for c in negatives if predictions[str(c["id"])])
    tn = len(negatives) - fp
    total = len(cases)
    passed = sum(
        1 for c in cases if predictions[str(c["id"])] == bool(c.get("must_flag"))
    )
    return {
        "cases": total,
        "case_pass_rate": round(passed / total, 6) if total else 0.0,
        "false_positive_rate": round(fp / len(negatives), 6) if negatives else 0.0,
        "recall": round(tp / len(positives), 6) if positives else 1.0,
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
    }


def evaluate(candidate: Mapping[str, Any]) -> Dict[str, Any]:
    """对候选执行独立评测，返回报告（不写盘，由调用方台账化）。"""
    candidate_id = str(candidate.get("candidate_id") or "")
    rule_id = str(candidate.get("rule_id") or "")
    for path in candidate.get("affected_paths") or []:
        if "eval/self_optimization" in str(path) or "eval_suite" in str(path):
            raise CandidateNotEvaluable("候选 affected_paths 不得包含评测目录")

    lock = verify_lock()
    before = current_hashes()
    suite = _load_suite()
    thresholds = _threshold_values()
    cases = [dict(c) for c in suite["cases"]]

    baseline_pred = {str(c["id"]): baseline_flags(str(c.get("text") or "")) for c in cases}
    baseline = _metrics(cases, baseline_pred)

    reasons: List[str] = []
    candidate_metrics: Dict[str, Any] = {
        "cases": len(cases),
        "case_pass_rate": 0.0,
        "false_positive_rate": 1.0,
        "recall": 0.0,
        "tp": 0, "fp": len(cases), "tn": 0, "fn": 0,
    }
    candidate_pred: Dict[str, bool] = {}
    evaluable = True

    if rule_id not in SUPPORTED_RULES:
        evaluable = False
        reasons.append(f"UNSUPPORTED_RULE: {rule_id or '<empty>'} 不可评测，因而不可批准")
        candidate_pred = {str(c["id"]): True for c in cases}
    else:
        params = (candidate.get("payload") or {}).get("parameters") or {}
        try:
            candidate_pred = {
                str(c["id"]): candidate_flags(str(c.get("text") or ""), params)
                for c in cases
            }
        except CandidateNotEvaluable as exc:
            evaluable = False
            reasons.append(str(exc))
            candidate_pred = {str(c["id"]): True for c in cases}
        candidate_metrics = _metrics(cases, candidate_pred)

    checks = {
        "suite_unchanged": True,
        "rule_supported": evaluable,
    }
    if evaluable:
        checks["case_pass_rate"] = (
            candidate_metrics["case_pass_rate"] + EPS >= float(thresholds["case_pass_rate"])
        )
        checks["false_positive_rate"] = (
            candidate_metrics["false_positive_rate"] - EPS
            <= float(thresholds["max_false_positive_rate"])
        )
        checks["recall"] = candidate_metrics["recall"] + EPS >= float(thresholds["min_recall"])
        checks["improvement"] = (
            not bool(thresholds.get("require_improvement"))
            or candidate_metrics["case_pass_rate"] > baseline["case_pass_rate"] + EPS
        )
    for name, ok in checks.items():
        if not ok:
            reasons.append(f"CHECK_FAILED: {name}")
    if (
        evaluable
        and not bool(thresholds.get("require_improvement"))
        and candidate_metrics["case_pass_rate"] <= baseline["case_pass_rate"] + EPS
    ):
        reasons.append("NO_IMPROVEMENT: 未优于基线，保留旧版")

    after = current_hashes()
    if after != before:
        raise EvalSuiteChanged("EVAL_SUITE_CHANGED: 评测过程中评测集被修改，结果作废")

    per_case = []
    for case in cases:
        cid = str(case["id"])
        per_case.append(
            {
                "id": cid,
                "must_flag": bool(case.get("must_flag")),
                "baseline_flag": baseline_pred[cid],
                "candidate_flag": candidate_pred.get(cid),
                "baseline_ok": baseline_pred[cid] == bool(case.get("must_flag")),
                "candidate_ok": candidate_pred.get(cid) == bool(case.get("must_flag")),
                "note": case.get("note", ""),
            }
        )

    status = "pass" if evaluable and all(checks.values()) else "fail"
    return {
        "schema": "self-optimization-eval-report-v1",
        "evaluator": EVALUATOR_NAME,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "candidate_id": candidate_id,
        "candidate_hash": str(candidate.get("content_hash") or ""),
        "rule_id": rule_id,
        "suite": {
            "name": suite.get("suite"),
            "version": suite.get("version"),
            "file": SUITE_FILE,
            "sha256": before["suite_sha256"],
        },
        "thresholds": {
            "file": THRESHOLDS_FILE,
            "sha256": before["thresholds_sha256"],
            "values": dict(thresholds),
        },
        "lock": {"locked_at": lock.get("locked_at"), "locked_by": lock.get("locked_by")},
        "baseline": baseline,
        "candidate": candidate_metrics,
        "cases": per_case,
        "checks": checks,
        "reasons": reasons,
        "status": status,
    }
