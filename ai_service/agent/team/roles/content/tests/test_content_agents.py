# -*- coding: utf-8 -*-
"""内容生产组：三个 Agent 的配置、端到端链路与底座行为验收。

桩的边界（只此三处，均为外部边界；过滤、闸门、绑定、失败计数全部真跑）：
1. ``pipeline_v32.check_ollama``      —— 本机模型探测；
2. ``pipeline_v32.search_literature_online`` / ``supplement_core_evidence``
   —— 外部文献 HTTP；
3. ``pipeline_v32.stage2_expand``     —— 唯一一次付费写作模型调用，用
   ``docs/samples`` 里已存在的母稿样本代替。

进程边界桩：``GenerationTaskService`` 原本 spawn 子进程执行 runner。测试把
``Popen`` 换成"就地调用同一个 runner.main"，好处是上面这些桩对 runner 可见；
任务的落库、鉴权、预扣、检查点、终态逻辑仍然走生产代码。
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

AI_SERVICE = Path(__file__).resolve().parents[5]
if str(AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE))

SAMPLE_DRAFT = AI_SERVICE.parent / "docs" / "samples" / "母稿-增肌蛋白质-修订V3-待审.md"


def _draft() -> str:
    return SAMPLE_DRAFT.read_text(encoding="utf-8")


def _pipeline_doubles(draft: str):
    """与既有文章测试同一套离线替身，边界只到模型与外部检索。"""
    sources = [
        {"pmid": "123", "title": "Protein exercise",
         "content": "Participants performed resistance exercise. " * 8},
        {"pmid": "456", "title": "Protein dose response",
         "content": "Protein intake per meal was measured in adults. " * 8},
        {"pmid": "789", "title": "Resistance training volume",
         "content": "Training volume was recorded across sessions. " * 8},
    ]
    return {
        "check_ollama": ((False, None), {}),
        "retrieve_from_kb": ([], {}),
        "gate3_kb_preprocess": (([], {"original": 0, "after_dedup": 0,
                                      "after_screen": 0, "dropped": []}), {}),
        "resolve_pubmed_keywords": ((['fixture'], False), {}),
        "search_literature_online": ((sources, "fixture"), {}),
        "gate2_topic_filter": ((sources, []), {}),
        "supplement_core_evidence": ((sources, {"status": "fixture"}), {}),
        "stage2_expand": (draft, {}),
        "verify_pmids_in_article": ((draft, {"total": 4, "verified": 4, "fake": []}), {}),
        "standardize_references": (draft, {}),
    }


@contextlib.contextmanager
def offline_pipeline(tmp_dir: Path, draft: str | None = None):
    import pipeline_v32 as pipeline
    doubles = _pipeline_doubles(draft if draft is not None else _draft())
    stack = contextlib.ExitStack()
    try:
        for name, (value, _kwargs) in doubles.items():
            stack.enter_context(patch.object(pipeline, name, return_value=value))
        stack.enter_context(patch.object(pipeline, "OUTPUT_DIR", str(tmp_dir)))
        stack.enter_context(patch.object(pipeline.time, "sleep"))
        stack.enter_context(patch.object(pipeline, "call_cloud",
                                         side_effect=AssertionError("unexpected cloud call")))
        stack.enter_context(patch.object(pipeline, "call_ollama",
                                         side_effect=AssertionError("local model unavailable")))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        yield pipeline
    finally:
        stack.close()


class _InlinePopen:
    """把子进程换成同进程执行同一个 runner（只桩进程边界）。"""

    def __init__(self, cmd, **kwargs):
        from agent.team.roles.content import runner
        self.pid = os.getpid()
        self.returncode = runner.main([str(cmd[-1])])

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


@pytest.fixture()
def dispatcher(tmp_path):
    from agent.team.access_gate import AccessGate, StaticRelationGateway
    from agent.team.roles.content.chain import build_content_dispatcher
    from agent.team.team_policy import TeamRunPolicy
    with patch("services.generation_tasks.subprocess.Popen", _InlinePopen):
        dispatcher = build_content_dispatcher(
            data_dir=str(tmp_path / "data"),
            relation_gateway=StaticRelationGateway(confirmed={(101, 202)}),
            daily_token_limit=10_000_000,
        )
        # 运行开关默认关闭；隔离测试按新契约显式注入授权，不读生产配置。
        dispatcher.run_policy = TeamRunPolicy.isolated(
            {"content.research", "content.writing", "content.verification"})
        dispatcher.service.poll_interval = 0
        yield dispatcher


def test_configs_are_consistent_and_tools_exist():
    from agent.team.roles.content.spec import validate_all
    report = validate_all()
    assert report["ok"] is True, json.dumps(report, ensure_ascii=False, indent=2)
    assert set(report["roles"]) == {"research", "writing", "verification"}
    for role in report["roles"].values():
        assert role["budget"]["max_tokens"] > 0


def test_chain_matches_direct_pipeline(tmp_path, dispatcher):
    from agent.team.contracts import BudgetLimits
    from agent.team.roles.content.chain import run_content_chain

    out_dir = tmp_path / "v32"
    with offline_pipeline(out_dir) as pipeline:
        report = run_content_chain(
            dispatcher, actor_id=101, subject_id=202,
            topic="增肌蛋白质", group="健身人群", keywords=[],
            chain_id="e2e-content-1",
        )
        direct = pipeline.run_pipeline("健身人群", "健身人群", "增肌蛋白质", [])

    assert report["status"] == "succeeded", json.dumps(report, ensure_ascii=False, indent=2)
    assert [step["role_id"] for step in report["steps"]] == \
        ["research", "writing", "verification"]
    assert all(step["status"] == "succeeded" for step in report["steps"]), report["steps"]

    research = report["outputs"]["research"]
    verification = report["outputs"]["verification"]
    direct_binding = direct["claim_binding"]

    # 1) 引用条数：研究段与直调流水线一致
    assert research["counts"]["citation_slots"] == len(direct["citation_slots"])
    # 2) 论断绑定状态与硬失败数：核查段与直调绑定逐项一致
    assert verification["counts"] == direct_binding["counts"], (
        verification["counts"], direct_binding["counts"])
    assert verification["coverage"] == direct_binding["coverage"]
    assert verification["hard_fail"] == direct_binding["hard_fail"]
    assert verification["claim_status"] == dict(sorted(
        __import__("collections").Counter(
            claim["status"] for claim in direct_binding["claims"]).items()))
    # 3) 写作段确实来自现有 pipeline，且研究产物被记录（未注入写作）
    writing = report["outputs"]["writing"]
    assert writing["article_chars"] == len(direct["article"])
    assert writing["evidence_alignment"]["research_supplied"] is True
    assert writing["evidence_alignment"]["slot_count_match"] is True

    # 4) 任务台账里恰好三条任务，且都能读回结果
    rows = dispatcher.service.store.list_recent(limit=10)
    assert len(rows) == 3, rows
    assert {row["status"] for row in rows} == {"succeeded"}


def test_over_budget_is_rejected_before_adapter(tmp_path, dispatcher):
    from agent.team.contracts import BudgetLimits
    from agent.team.roles.content.chain import run_content_chain

    with offline_pipeline(tmp_path / "v32"):
        report = run_content_chain(
            dispatcher, actor_id=101, subject_id=202,
            topic="增肌蛋白质", group="健身人群",
            chain_id="e2e-budget-1",
            limits_override=BudgetLimits(max_tokens=1000, max_calls=2),
        )

    assert report["status"] == "failed"
    assert report["failed_role"] == "research"
    assert "BUDGET" in report["error_code"], report
    rows = dispatcher.service.store.list_recent(limit=10)
    assert len(rows) == 1, rows
    # 预扣被拒时不应产生 step_start/step_done
    run_dirs = list((tmp_path / "data" / "generation-tasks").rglob("execution.jsonl"))
    assert run_dirs, "缺少执行日志"
    events = [json.loads(line)["event"]
              for line in run_dirs[0].read_text(encoding="utf-8").splitlines()]
    assert "step_start" not in events and "step_done" not in events, events
    snapshot = dispatcher.ledger.snapshot(report["steps"][0]["task_id"])
    assert snapshot["calls"] == 0


def test_cross_subject_dispatch_is_denied(tmp_path, dispatcher):
    from agent.team.contracts import AccessDenied
    from agent.team.roles.content.chain import run_content_chain

    with offline_pipeline(tmp_path / "v32"):
        with pytest.raises(AccessDenied):
            run_content_chain(
                dispatcher, actor_id=101, subject_id=999,
                topic="增肌蛋白质", group="健身人群",
                chain_id="e2e-denied-1",
            )
    assert dispatcher.service.store.list_recent(limit=10) == []


def test_upstream_failure_stops_chain_without_partial_task(tmp_path, dispatcher):
    from agent.team.roles.content.chain import run_content_chain

    with offline_pipeline(tmp_path / "v32"):
        import pipeline_v32 as pipeline
        with patch.object(pipeline, "stage2_expand",
                          side_effect=RuntimeError("model exploded")):
            report = run_content_chain(
                dispatcher, actor_id=101, subject_id=202,
                topic="增肌蛋白质", group="健身人群",
                chain_id="e2e-failure-1",
            )

    assert report["status"] == "failed"
    assert report["failed_role"] == "writing"
    assert report["steps"][-1]["role_id"] == "writing"
    assert "model exploded" in (report.get("error_message") or "")
    rows = dispatcher.service.store.list_recent(limit=10)
    assert len(rows) == 2, rows                      # 研究 + 写作，核查未提交
    writing_row = next(row for row in rows if row["status"] == "failed")
    assert writing_row["status"] == "failed"
    assert writing_row["error_code"] == "STEP_ADAPTER_FAILED"
    # 没有留下"半成功"结果：失败任务的结果文件只有错误码，没有 result
    results = [json.loads(path.read_text(encoding="utf-8"))
               for path in (tmp_path / "data" / "generation-tasks").rglob("result.json")]
    failed_results = [item for item in results
                      if item.get("error_code") == "STEP_ADAPTER_FAILED"]
    assert len(failed_results) == 1, results
    assert "result" not in failed_results[0]


def test_chain_treats_skipped_step_as_failure():
    """执行层跳过步骤时任务级仍可能报 succeeded；链路必须按失败收口。"""
    from agent.team.roles.content.chain import _blocked_reason

    assert _blocked_reason({
        "status": "blocked", "state": "skipped",
        "skipped_reason": "dependency_blocked:research",
    }) == "dependency_blocked:research"
    assert _blocked_reason({"status": "blocked", "state": "skipped"}) == "blocked"
    assert _blocked_reason({"status": "completed", "state": "completed"}) == ""
    assert _blocked_reason(None) == ""


# ------------------------------------------------- 记忆 P2 第二批：文章链路边界

CONTENT_PACKAGE = AI_SERVICE / "agent" / "team" / "roles" / "content"
# 个人数据模块：文章生成链路一旦 import 它们，就可能把个人记忆带进公开正文。
FORBIDDEN_MODULES = ("memory", "services.subject_facts",
                     "conversation.memory_extract", "context.user_context",
                     "context.trust")


def _content_runtime_files():
    for path in sorted(CONTENT_PACKAGE.rglob("*.py")):
        parts = set(path.parts)
        if "__pycache__" in parts or "tests" in parts:
            continue
        yield path


def test_content_chain_never_imports_personal_memory():
    """文章链路不得 import 任何个人记忆/档案模块（静态断言）。"""
    import ast

    violations = []
    for path in _content_runtime_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                if not name:
                    continue
                if any(name == module or name.startswith(module + ".")
                       for module in FORBIDDEN_MODULES):
                    violations.append(f"{path.name}: import {name}")
        text = path.read_text(encoding="utf-8")
        if "injection_block(" in text or "user_profile(" in text:
            violations.append(f"{path.name}: 出现个人数据注入调用")

    assert violations == [], "文章链路不得注入个人数据：" + "；".join(violations)
