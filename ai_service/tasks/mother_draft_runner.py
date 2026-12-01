# -*- coding: utf-8 -*-
"""母稿生成子进程执行器。

为什么放到子进程里
------------------
`pipeline_v32.run_pipeline` 是纯同步的长计算（本地 Ollama 出框架 → 云端外扩 →
本地校验），Python 线程无法安全地中途杀死。放进独立子进程后，取消 = 杀进程树，
时间上限 = 杀进程树，服务重启后父进程还能根据结果文件判断任务到底完成没有。

与 `routers/chat.py::_generate_mother_draft_v32` 输出结构保持一致，父进程
（services/generation_tasks.py）只认这里写出的完整 `result.json`。

退出码
    0  成功（result.json 是完整结果）
    2  流水线失败（result.json 带 error 字段，父进程记 MODEL_FAILED）
    3  执行器自身异常（父进程记 PIPELINE_ERROR）
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback
from pathlib import Path


def _atomic_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _progress(run_dir: Path, stage: str) -> None:
    """给父进程/运维看的粗粒度进度（不参与状态判定）。"""
    try:
        _atomic_write(run_dir / "progress.json", {
            "stage": stage, "pid": os.getpid(), "at": time.time(),
        })
    except Exception:  # noqa: BLE001 - 进度写失败不能影响生成
        pass


def generate(payload: dict) -> dict:
    """与 _generate_mother_draft_v32 同构：返回结果 dict，失败时带 error。"""
    topic = payload.get("topic") or ""
    group = payload.get("group") or "普通人"
    persona = payload.get("persona") or ""
    keywords = payload.get("keywords") or []
    food_ids = payload.get("food_ids") or []
    try:
        from pipeline_v32 import run_pipeline

        options = {}
        if food_ids:
            from services.food_evidence import fetch_catalog_dataset

            options["food_dataset"] = fetch_catalog_dataset(food_ids)
        result = run_pipeline(group, persona, topic, keywords, **options)
        if not result:
            return {"error": "流水线未返回结果（Stage 1 本地框架生成失败）"}
        article = (result.get("article") or "").strip()
        if not article:
            return {"error": "流水线返回空母稿"}
        return {
            "article": article,
            "validation": result.get("validation"),
            "tracker": result.get("tracker"),
            "output_file": result.get("output_file"),
            "food_dataset": options.get("food_dataset"),
            "pipeline_version": result.get("pipeline_version"),
            "checkpoint_id": result.get("checkpoint_id"),
            "input_sha256": result.get("input_sha256"),
            "retrieval_report": result.get("retrieval_report"),
            "article_topic_report": result.get("article_topic_report"),
            "evidence_pack_report": result.get("evidence_pack_report"),
            "evidence_gate_report": result.get("evidence_gate_report"),
            "claim_ledger": result.get("claim_ledger"),
            "claim_review": result.get("claim_review"),
            "medical_interpretation_review": result.get("medical_interpretation_review"),
            "paragraph_claim_report": result.get("paragraph_claim_report"),
            "article_plan": result.get("article_plan"),
            "plan_report": result.get("plan_report"),
            "generation_strategy": result.get("generation_strategy"),
            "scope_report": result.get("scope_report"),
            "chart_normalization_report": result.get("chart_normalization_report"),
        }
    except Exception as exc:  # noqa: BLE001 - 失败要落盘给父进程判定
        checkpoint_path = getattr(exc, "checkpoint_path", None)
        checkpoint_id = getattr(exc, "checkpoint_id", None) or (
            Path(checkpoint_path).name if checkpoint_path else None)
        return {
            "error": "流水线异常: %s" % exc,
            "error_type": type(exc).__name__,
            "retrieval_report": getattr(exc, "retrieval_report", None),
            # 只能给出 checkpoint 目录名（run-<uuid>），不能把本地绝对路径透给调用方。
            "checkpoint_id": checkpoint_id,
        }


def main(argv: list) -> int:
    if len(argv) < 2:
        print("usage: python -m tasks.mother_draft_runner <job.json>", file=sys.stderr)
        return 3
    job_path = Path(argv[1])
    payload = json.loads(job_path.read_text(encoding="utf-8"))
    result_path = Path(payload["result_path"])
    run_dir = result_path.parent
    _progress(run_dir, "started")
    try:
        result = generate(payload)
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        result = {"error": "执行器异常: %s" % exc, "error_type": type(exc).__name__}
        _atomic_write(result_path, result)
        return 3
    _atomic_write(result_path, result)
    _progress(run_dir, "failed" if result.get("error") else "finished")
    return 2 if result.get("error") else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
