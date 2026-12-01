# -*- coding: utf-8 -*-
"""连续 10 个候选任务的测评执行器（WP-03）。

只做测评，不改候选生成逻辑
--------------------------
脚本不重新实现生成、拆分、审核或发布，只调用既有入口，并把每次任务的结果
写进 `tasks/batch_ledger.py` 的台账：

1. `pipeline`：直接调用 `pipeline_v32.run_pipeline`（本进程内，支持 MODEL_STUB 离线跑）；
2. `http`：调用 AI 服务 `/api/v1/articles/mother-draft`（真实模型，消耗额度）；
3. `java-candidate`：调用 Java `POST /api/articles/{id}/candidates/generate`，
   带 `generationId` 幂等键，并自动做一次同键重试，验证"不重复生成"。

输出
----
`<out-dir>/ledger.db`、`task-XX/result.json|error.txt`、`summary.json`、`report.md`。
失败任务保留异常栈与检查点路径；成本缺失一律记 `unknown`，不写 0。

示例
----
    # 离线 10 条（不调真实模型，用于验证恢复/台账/报告）
    MODEL_STUB=1 MODEL_STUB_FILE=... python scripts/candidate_batch_eval.py \
        --batch-id wp03-offline --runner pipeline --out-dir test_results/wp03-offline

    # 真实模型 10 条（消耗额度）
    python scripts/candidate_batch_eval.py \
        --batch-id wp03-live --runner pipeline --allow-live \
        --price-per-token 0.000002 --out-dir test_results/wp03-live

    # Java 候选端点（需要后端 + 管理员 token）
    python scripts/candidate_batch_eval.py --runner java-candidate \
        --java-base http://localhost:8082 --java-token "$TOKEN" \
        --article-ids 74,74,... --batch-id wp03-java
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

AI_SERVICE_DIR = Path(__file__).resolve().parent.parent
if str(AI_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE_DIR))

from tasks.batch_ledger import (  # noqa: E402
    COST_UNKNOWN,
    STATUS_FAILED,
    STATUS_SUCCESS,
    BatchLedger,
    cost_from_tokens,
    now_iso,
)

DEFAULT_TASKS: List[Dict[str, Any]] = [
    {"topic": "膳食纤维与肠道健康", "persona": "普通成年人"},
    {"topic": "优质蛋白的日常来源", "persona": "健身人群"},
    {"topic": "孕期叶酸补充要点", "persona": "孕妇"},
    {"topic": "青少年早餐与学习状态", "persona": "青少年"},
    {"topic": "老年人肌肉衰减与蛋白质", "persona": "老年人"},
    {"topic": "控糖饮食的主食选择", "persona": "糖尿病患者"},
    {"topic": "运动后补水的常见误区", "persona": "健身人群"},
    {"topic": "乳糖不耐受如何选奶", "persona": "普通成年人"},
    {"topic": "儿童零食与添加糖", "persona": "青少年"},
    {"topic": "高血压人群的钠摄入", "persona": "老年人"},
]


# ======================================================================
# 结果解析
# ======================================================================
def tokens_from_tracker(tracker: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not tracker:
        return None
    return {
        "local": tracker.get("local_total"),
        "cloud": tracker.get("cloud_total"),
        "total": tracker.get("total"),
        "calls": tracker.get("calls"),
        "estimated": True,
    }


def _nested_total(value: Any) -> Optional[int]:
    if isinstance(value, dict):
        total = value.get("total")
        return total if isinstance(total, (int, float)) else None
    if isinstance(value, (int, float)):
        return int(value)
    return None


def tokens_from_ai_data(tokens: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """AI 服务 `data.tokens` 的口径：{local:{total,calls}, cloud:{...}, total}。"""
    if not isinstance(tokens, dict):
        return None
    local, cloud = tokens.get("local"), tokens.get("cloud")
    calls = tokens.get("calls")
    if calls is None:
        parts = [v.get("calls") for v in (local, cloud)
                 if isinstance(v, dict) and isinstance(v.get("calls"), (int, float))]
        calls = int(sum(parts)) if parts else None
    return {
        "local": _nested_total(local),
        "cloud": _nested_total(cloud),
        "total": tokens.get("total"),
        "calls": calls,
        "estimated": bool(tokens.get("estimated", True)),
    }


def quality_from_validation(validation: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(validation, dict):
        return {"basis": "no_validation", "reasons": []}
    reasons: List[str] = []
    for tag in validation.get("missing") or []:
        reasons.append(f"缺失标签 {tag}")
    for error in validation.get("chart_errors") or []:
        reasons.append(str(error))
    for error in validation.get("structure_errors") or []:
        reasons.append(str(error))
    for item in validation.get("unsupported_percentages") or []:
        text = f"无证据比例 {item}"
        if not any(str(item) in reason for reason in reasons):
            reasons.append(text)
    deduped = list(dict.fromkeys(reasons))
    return {
        "basis": "pipeline_validation",
        "pass": validation.get("pass"),
        "structure_errors": len(validation.get("structure_errors") or []),
        "chart_errors": len(validation.get("chart_errors") or []),
        "missing_tags": validation.get("missing") or [],
        "chart_warnings": len(validation.get("chart_warnings") or []),
        "unsupported_percentages": len(validation.get("unsupported_percentages") or []),
        "claim_requires_review": validation.get("claim_requires_review"),
        "score": validation.get("score"),
        "reasons": deduped,
    }


def classify_failure(exc: BaseException) -> str:
    name = type(exc).__name__.lower()
    text = str(exc).lower()
    if isinstance(exc, TimeoutError) or "timeout" in name or "timed out" in text:
        return "timeout"
    if "connection" in text or "network" in text or "refused" in text:
        return "network"
    if "validation" in text:
        return "validation_failed"
    if "empty" in text or "为空" in text:
        return "empty_output"
    if "artifact" in text or "产物" in text:
        return "artifact_missing"
    return f"exception:{type(exc).__name__}"


def classify_result_error(text: str) -> str:
    low = (text or "").lower()
    for key, label in (
        ("timeout", "timeout"),
        ("超时", "timeout"),
        ("connection", "network"),
        ("network", "network"),
        ("模型", "model_unavailable"),
        ("model", "model_unavailable"),
        ("校验", "validation_failed"),
        ("validation", "validation_failed"),
        ("空", "empty_output"),
        ("artifact", "artifact_missing"),
    ):
        if key in low:
            return label
    return "upstream_error"


def _sha256_text(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ======================================================================
# 执行器
# ======================================================================
class PipelineRunner:
    """进程内调用 pipeline_v32。默认拒绝真实模型，避免误烧额度。"""

    name = "pipeline"

    def __init__(self, allow_live: bool):
        self.allow_live = allow_live
        self._module = None

    def _load(self):
        if self._module is None:
            stub = os.getenv("MODEL_STUB", "").strip() in ("1", "true", "yes")
            if not stub and not self.allow_live:
                raise RuntimeError(
                    "未开启 MODEL_STUB 且未传 --allow-live：拒绝调用真实模型（会消耗额度）")
            import pipeline_v32  # noqa: F401
            self._module = pipeline_v32
        return self._module

    def run(self, task: Dict[str, Any], artifact_dir: Path) -> Dict[str, Any]:
        module = self._load()
        result = module.run_pipeline(
            task.get("persona") or "普通成年人",
            task.get("persona") or "普通成年人",
            task["topic"],
            task.get("keywords"),
        )
        return result or {}

    def tokens(self, result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return tokens_from_tracker(result.get("tracker"))

    def quality(self, result: Dict[str, Any]) -> Dict[str, Any]:
        return quality_from_validation(result.get("validation"))


class HttpRunner:
    """调用 AI 服务的母稿端点。"""

    name = "http"

    def __init__(self, base_url: str, timeout: float, allow_live: bool):
        if not allow_live:
            raise RuntimeError("http 执行器会调用真实模型，必须显式传 --allow-live")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def run(self, task: Dict[str, Any], artifact_dir: Path) -> Dict[str, Any]:
        import requests
        body = {
            "topic": task["topic"],
            "target_crowd": task.get("persona") or "普通成年人",
        }
        if task.get("keywords"):
            body["keywords"] = task["keywords"]
        started = time.time()
        resp = requests.post(f"{self.base_url}/api/v1/articles/mother-draft",
                             json=body, timeout=self.timeout)
        elapsed = time.time() - started
        try:
            payload = resp.json()
        except Exception:
            raise RuntimeError(f"AI 服务返回非 JSON（HTTP {resp.status_code}）")
        if resp.status_code != 200:
            raise RuntimeError(f"AI 服务 HTTP {resp.status_code}: {payload.get('message')}")
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise RuntimeError("AI 服务响应缺少 data")
        data["_http_elapsed_seconds"] = round(elapsed, 3)
        return data

    def tokens(self, result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return tokens_from_ai_data(result.get("tokens"))

    def quality(self, result: Dict[str, Any]) -> Dict[str, Any]:
        return quality_from_validation(result.get("validation"))


class JavaCandidateRunner:
    """调用 Java 候选生成端点，并用同一 generationId 做一次重试验证。"""

    name = "java-candidate"

    def __init__(self, base_url: str, token: str, timeout: float,
                 verify_idempotency: bool = True):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.verify_idempotency = verify_idempotency

    def _post(self, url: str, body: Dict[str, Any]) -> Dict[str, Any]:
        import requests
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        resp = requests.post(url, json=body, headers=headers, timeout=self.timeout)
        try:
            payload = resp.json()
        except Exception:
            raise RuntimeError(f"Java 返回非 JSON（HTTP {resp.status_code}）")
        if resp.status_code != 200:
            raise RuntimeError(f"Java HTTP {resp.status_code}: {payload}")
        return payload

    def run(self, task: Dict[str, Any], artifact_dir: Path) -> Dict[str, Any]:
        article_id = task.get("article_id")
        if not article_id:
            raise ValueError("java-candidate 每个任务必须给 article_id")
        generation_id = task["_generation_id"]
        url = f"{self.base_url}/api/articles/{article_id}/candidates/generate"
        candidate = self._post(url, {"generationId": generation_id, "foodIds": []})
        report = _load_json(candidate.get("reportJson"))
        context = report.get("generationContext") if isinstance(report, dict) else {}
        tokens = context.get("tokens") if isinstance(context, dict) else None

        retry = None
        if self.verify_idempotency:
            t0 = time.perf_counter()
            again = self._post(url, {"generationId": generation_id, "foodIds": []})
            retry = {
                "elapsed_ms": int((time.perf_counter() - t0) * 1000),
                "same_candidate_id": again.get("id") == candidate.get("id"),
                "candidate_id": again.get("id"),
            }
        return {
            "candidate": candidate,
            "report": report,
            "tokens": tokens,
            "_retry": retry,
        }

    def tokens(self, result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return tokens_from_ai_data(result.get("tokens"))

    def quality(self, result: Dict[str, Any]) -> Dict[str, Any]:
        report = result.get("report") or {}
        candidate = result.get("candidate") or {}
        gate = report.get("gateStatus")
        technical = report.get("technicalStatus") or candidate.get("technicalStatus")
        passed = None
        if gate is not None or technical is not None:
            passed = gate != "rejected" and technical not in ("failed", "error")
        return {
            "basis": "java_candidate_gate",
            "gateStatus": gate,
            "technicalStatus": technical,
            "candidateStatus": candidate.get("status"),
            "blockers": report.get("blockers"),
            "warnings": report.get("warnings"),
            "pass": passed,
        }


def _load_json(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str) or not value.strip():
        return {}
    try:
        return json.loads(value)
    except Exception:
        return {}


# ======================================================================
# 主流程
# ======================================================================
def load_tasks(path: Optional[str], runner_name: str) -> List[Dict[str, Any]]:
    if path:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, list) or not data:
            raise ValueError("tasks 文件必须是非空 JSON 数组")
        tasks = data
    else:
        tasks = [dict(item) for item in DEFAULT_TASKS]
    for index, task in enumerate(tasks, start=1):
        task.setdefault("seq", index)
        if not task.get("topic"):
            raise ValueError(f"第 {index} 个任务缺少 topic")
        if runner_name == "java-candidate":
            if not task.get("article_id"):
                raise ValueError("java-candidate 模式要求每个任务提供 article_id")
            task["_generation_id"] = (
                f"wp03-{task['seq']:02d}-{_sha256_text(json.dumps(task, ensure_ascii=False, sort_keys=True))[:12]}")
    return tasks


def build_runner(args) -> Any:
    if args.runner == "pipeline":
        return PipelineRunner(allow_live=args.allow_live)
    if args.runner == "http":
        return HttpRunner(args.ai_base, args.timeout, allow_live=args.allow_live)
    if args.runner == "java-candidate":
        token = args.java_token or os.getenv("CANDIDATE_EVAL_JAVA_TOKEN", "")
        if not token:
            raise RuntimeError("java-candidate 需要 --java-token 或 CANDIDATE_EVAL_JAVA_TOKEN")
        return JavaCandidateRunner(args.java_base, token, args.timeout,
                                   verify_idempotency=not args.no_idempotency_check)
    raise ValueError(f"未知 runner: {args.runner}")


def write_task_artifacts(artifact_dir: Path, seq: int, payload: Any) -> str:
    task_dir = artifact_dir / f"task-{seq:02d}"
    task_dir.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    (task_dir / "result.json").write_text(text, encoding="utf-8")
    return _sha256_text(text)


def write_failure_artifacts(artifact_dir: Path, seq: int, exc: BaseException) -> str:
    task_dir = artifact_dir / f"task-{seq:02d}"
    task_dir.mkdir(parents=True, exist_ok=True)
    detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    (task_dir / "error.txt").write_text(detail, encoding="utf-8")
    return str(task_dir)


def run_batch(args) -> Dict[str, Any]:
    out_dir = Path(args.out_dir or (Path("test_results") / "candidate-batch" / args.batch_id)).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    artifact_root = out_dir / "artifacts"
    artifact_root.mkdir(parents=True, exist_ok=True)

    tasks = load_tasks(args.tasks_file, args.runner)
    ledger = BatchLedger(str(out_dir / "ledger.db"))
    ledger.prepare(args.batch_id, tasks, args.runner)
    recovered = ledger.recover_running(args.batch_id) if args.resume else 0

    # 检查点落在本批次目录，避免与其他并行任务混在一起；替身计数保留用户显式配置。
    os.environ["PIPELINE_OUTPUT_DIR"] = str(out_dir / "checkpoints")
    stub_mode = os.getenv("MODEL_STUB", "").strip() in ("1", "true", "yes")
    if stub_mode:
        os.environ.setdefault("MODEL_STUB_COUNTER", str(artifact_root / "model-calls.txt"))
    model_calls_start = _count_lines(os.getenv("MODEL_STUB_COUNTER", ""))

    runner = build_runner(args)

    executed_now = 0
    started_at = now_iso()
    stopped_by_simulation = False

    for task in tasks:
        seq = int(task["seq"])
        row = _find(ledger.list_tasks(args.batch_id), seq)
        if row is None:
            continue
        if row["status"] == STATUS_SUCCESS:
            # 无论是否显式 --resume，已完成任务都直接复用，绝不再次生成。
            ledger.mark_resumed(args.batch_id, seq)
            continue
        if row["status"] == STATUS_FAILED and not args.retry_failed:
            continue
        if args.simulate_interrupt is not None and executed_now >= args.simulate_interrupt:
            stopped_by_simulation = True
            break

        ledger.mark_running(args.batch_id, seq)
        t0 = time.perf_counter()
        try:
            result = runner.run(task, artifact_root)
            duration_ms = int((time.perf_counter() - t0) * 1000)
            error_text = str(result.get("error") or "") if isinstance(result, dict) else ""
            if error_text:
                raise RuntimeError(error_text)
            if args.runner == "pipeline" and not result.get("article"):
                raise RuntimeError("流水线返回空正文（empty_output）")
            tokens = runner.tokens(result)
            cost = cost_from_tokens(tokens, args.price_per_token)
            quality = runner.quality(result)
            sha = write_task_artifacts(artifact_root, seq, result)
            checkpoint = result.get("checkpoint_id")
            ledger.mark_success(
                args.batch_id, seq, duration_ms=duration_ms, tokens=tokens, cost=cost,
                quality_pass=quality.get("pass"), quality=quality,
                artifact_dir=str(artifact_root / f"task-{seq:02d}"),
                checkpoint_id=checkpoint, result_sha256=sha)
            executed_now += 1
            print(f"[{seq:02d}] success {duration_ms}ms cost={cost['status']}")
        except BaseException as exc:  # noqa: BLE001 - 测评脚本必须把失败落账后继续
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            duration_ms = int((time.perf_counter() - t0) * 1000)
            failure_class = classify_failure(exc)
            artifact_dir = write_failure_artifacts(artifact_root, seq, exc)
            checkpoint = getattr(exc, "checkpoint_id", None) or getattr(exc, "checkpoint_path", None)
            ledger.mark_failed(
                args.batch_id, seq, duration_ms=duration_ms,
                failure_class=failure_class, error=f"{type(exc).__name__}: {exc}",
                tokens=None, cost=cost_from_tokens(None, args.price_per_token),
                artifact_dir=artifact_dir, checkpoint_id=checkpoint)
            executed_now += 1
            print(f"[{seq:02d}] failed {failure_class} {duration_ms}ms")

    summary = ledger.summary(args.batch_id)
    model_calls_end = _count_lines(os.getenv("MODEL_STUB_COUNTER", ""))
    rows = ledger.list_tasks(args.batch_id)
    starts = [row["started_at"] for row in rows if row.get("started_at")]
    finishes = [row["finished_at"] for row in rows if row.get("finished_at")]
    summary.update({
        "runner": args.runner,
        "model_stub": stub_mode,
        "allow_live": bool(args.allow_live),
        "price_per_token": args.price_per_token,
        "started_at": started_at,
        "finished_at": now_iso(),
        "batch_started_at": min(starts) if starts else None,
        "batch_finished_at": max(finishes) if finishes else None,
        "recovered_running": recovered,
        "simulated_interrupt": stopped_by_simulation,
        "stub_model_calls_start": model_calls_start,
        "stub_model_calls_end": model_calls_end,
        "stub_model_calls_added": max(0, model_calls_end - model_calls_start),
        "out_dir": str(out_dir),
    })
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report = render_report(ledger.list_tasks(args.batch_id), summary)
    (out_dir / "report.md").write_text(report, encoding="utf-8")
    if stopped_by_simulation:
        # 保留中断现场，避免 resume 后覆盖掉"中断时只完成了 N 条"的证据。
        (out_dir / "summary-interrupted.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (out_dir / "report-interrupted.md").write_text(report, encoding="utf-8")
    print(f"report: {out_dir / 'report.md'}")
    return summary


def _count_lines(path: str) -> int:
    if not path or not os.path.exists(path):
        return 0
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as handle:
            return sum(1 for _ in handle)
    except OSError:
        return 0


def _find(rows: List[Dict[str, Any]], seq: int) -> Optional[Dict[str, Any]]:
    for row in rows:
        if int(row["seq"]) == seq:
            return row
    return None


# ======================================================================
# 报告
# ======================================================================
def render_report(rows: List[Dict[str, Any]], summary: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append(f"# 连续候选任务测评报告 · {summary['batch_id']}\n")
    lines.append(f"- 执行器：`{summary['runner']}`")
    lines.append(f"- 模型替身：`{'是（MODEL_STUB）' if summary['model_stub'] else '否'}`")
    if summary["model_stub"]:
        lines.append("- **本轮为替身模型，结果只证明台账/恢复/报告链路，不能用于质量或成本结论。**")
    lines.append(f"- 单价：`{summary['price_per_token'] if summary['price_per_token'] is not None else '未配置 → 成本记为 unknown'}`")
    if summary["price_per_token"] is not None:
        lines.append("- 单价是本次测评的**假设值**（按总 token 折算），不是供应商账单；"
                     "真实账单需以控制台为准。")
    lines.append(f"- 起止：{summary.get('batch_started_at') or summary['started_at']} → "
                 f"{summary.get('batch_finished_at') or summary['finished_at']}")
    lines.append(f"- 恢复的 running 记录：{summary['recovered_running']}；"
                 f"本次复用已完成任务：{summary['resumed_count']}；"
                 f"本次模拟中断：{'是' if summary['simulated_interrupt'] else '否'}")
    if summary["model_stub"]:
        lines.append(f"- 替身模型调用次数：本次新增 {summary['stub_model_calls_added']}；"
                     f"累计 {summary['stub_model_calls_end']}"
                     f"（复用已完成任务时应为 0 新增）")
    lines.append("")
    lines.append("## 1. 逐条记录\n")
    lines.append("| # | 主题 | 状态 | 耗时(ms) | tokens(local/cloud/total) | 成本 | 质量闸门 | 未通过原因 | 尝试 | 失败分类 |")
    lines.append("|---|---|---|---:|---|---|---|---|---:|---|")
    for row in rows:
        tokens = row.get("tokens_json") or {}
        token_text = "-"
        if tokens:
            token_text = f"{tokens.get('local')}/{tokens.get('cloud')}/{tokens.get('total')}"
        if row["cost_status"] == "known":
            cost_text = str(row["cost_amount"])
        elif row["cost_status"] == COST_UNKNOWN:
            cost_text = "unknown"
        else:
            cost_text = "-"
        quality = "-"
        if row["quality_pass"] is not None:
            quality = "通过" if row["quality_pass"] else "未通过"
        quality_detail = row.get("quality_json") or {}
        reasons = quality_detail.get("reasons") or []
        reason_text = "；".join(str(r) for r in reasons)[:120] if reasons else "-"
        lines.append(
            f"| {row['seq']} | {row['topic']} | {row['status']} | "
            f"{row['duration_ms'] if row['duration_ms'] is not None else '-'} | "
            f"{token_text} | {cost_text} | {quality} | {reason_text} | {row['attempts']} | "
            f"{row['failure_class'] or '-'} |")
    lines.append("")
    lines.append("## 2. 汇总\n")
    lines.append(f"- 任务总数：{summary['total']}；成功 {summary['success']}；失败 {summary['failed']}；"
                 f"中断 {summary['interrupted']}；未执行 {summary['pending']}")
    lines.append(f"- 成功率（已执行口径）：{summary['success_rate']:.1%}；"
                 f"全批次口径：{summary['overall_success_rate']:.1%}")
    lines.append(f"- 耗时 P50/P95：{summary['p50_ms']}/{summary['p95_ms']} ms"
                 f"（{summary['duration_basis']}）")
    lines.append(f"- 返工次数（重跑 + 人工返工）：{summary['rework_count']}")
    lines.append(f"- 质量闸门：{summary['quality_passed']}/{summary['quality_checked']} 通过"
                 f"（{summary['quality_pass_rate']:.1%}）")
    if summary["cost_complete"]:
        lines.append(f"- 成本：{summary['cost_known_total']}（{summary['cost_known_tasks']} 条有记录）")
    else:
        lines.append(
            f"- 成本：**不完整**。已知合计 {summary['cost_known_total']}，"
            f"unknown {summary['cost_unknown_tasks']} 条"
            f"（seq {summary['cost_unknown_seqs']}），"
            f"缺失记录 {summary['cost_missing_record_seqs']}。"
            "缺单价/缺用量不等于 0。")
    lines.append(f"- 失败分类：{summary['failure_classes'] or '无'}")
    lines.append("")
    lines.append("## 3. 结论\n")
    lines.append(_conclusion(summary))
    lines.append("")
    return "\n".join(lines)


def _conclusion(summary: Dict[str, Any]) -> str:
    if summary["model_stub"]:
        return ("本轮使用模型替身，**不能**据此判断质量、成本或是否扩量；"
                "需要真实模型复跑同一批次后再下结论。")
    if summary["total"] < 10:
        return (f"本批次只有 {summary['total']} 条任务，**样本不足 10 条**，只能作为冒烟结果，"
                "不外推成功率、成本或质量。")
    notes = []
    if summary["success_rate"] < 1.0:
        notes.append("存在失败任务，按 docs/177 的停止条件应先修交付链路，不扩量。")
    if not summary["cost_complete"]:
        notes.append("成本不完整（unknown/缺失），不能计算单篇成本，也不能与人工成本比较。")
    if summary["quality_pass_rate"] < 1.0:
        notes.append("质量闸门未全通过，候选应保持待审，不对外发布。")
    if not notes:
        notes.append("本批次成功、成本与质量记录完整；是否扩量仍需结合人工审核工时与真实用户试用。")
    return " ".join(notes)


# ======================================================================
# CLI
# ======================================================================
def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="连续候选任务测评（WP-03）")
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--tasks-file", help="可选 JSON 数组；缺省用内置 10 条")
    parser.add_argument("--runner", default="pipeline",
                        choices=["pipeline", "http", "java-candidate"])
    parser.add_argument("--out-dir")
    parser.add_argument("--resume", action="store_true",
                        help="复用已成功任务，并把遗留 running 标为 interrupted")
    parser.add_argument("--retry-failed", action="store_true",
                        help="resume 时重跑失败任务（默认保留失败记录）")
    parser.add_argument("--simulate-interrupt", type=int, default=None,
                        help="完成 N 条后主动退出，用于验证恢复不重复生成")
    parser.add_argument("--allow-live", action="store_true",
                        help="允许真实模型调用（pipeline/http）")
    parser.add_argument("--ai-base", default="http://127.0.0.1:8002")
    parser.add_argument("--java-base", default="http://127.0.0.1:8082")
    parser.add_argument("--java-token", default="")
    parser.add_argument("--article-ids", default="",
                        help="java-candidate 用：逗号分隔的文章 ID，按任务顺序对应")
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--price-per-token", type=float, default=None,
                        help="单一 token 单价；不传则成本记 unknown")
    parser.add_argument("--no-idempotency-check", action="store_true",
                        help="java-candidate 模式跳过同 generationId 重试验证")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    if args.runner == "java-candidate" and args.article_ids:
        ids = [int(x.strip()) for x in args.article_ids.split(",") if x.strip()]
        if args.tasks_file is None:
            if len(ids) != len(DEFAULT_TASKS):
                raise SystemExit("--article-ids 数量必须与内置 10 条任务一致，或用 --tasks-file 指定任务")
            tasks = [dict(item) for item in DEFAULT_TASKS]
            for task, article_id in zip(tasks, ids):
                task["article_id"] = article_id
            tmp = Path(args.out_dir or (Path("test_results") / "candidate-batch" / args.batch_id))
            tmp.mkdir(parents=True, exist_ok=True)
            tasks_file = tmp / "tasks.json"
            tasks_file.write_text(json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8")
            args.tasks_file = str(tasks_file)
    try:
        summary = run_batch(args)
    except KeyboardInterrupt:
        print("interrupted by user; ledger keeps partial results", file=sys.stderr)
        return 130
    if summary.get("simulated_interrupt"):
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
