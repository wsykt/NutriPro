# -*- coding: utf-8 -*-
"""端到端对照探针：三个 Agent 依次分派，再与直调现有 pipeline 比对。

用法：``python e2e_probe.py <out.json>``（在 ai_service 下运行）。
桩边界与 ``tests/test_content_agents.py`` 一致：只替身外部模型探测、外部文献
HTTP、唯一一次付费写作调用；过滤、闸门、绑定、失败计数全部真跑。
进程边界用就地执行同一个 runner 代替 spawn。
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

AI_SERVICE = Path(__file__).resolve().parents[5]
if str(AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE))


class InlinePopen:
    def __init__(self, cmd, **kwargs):
        from agent.team.roles.content import runner
        self.pid = os.getpid()
        self.returncode = runner.main([str(cmd[-1])])

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


def pipeline_doubles(draft: str):
    sources = [
        {"pmid": "123", "title": "Protein exercise",
         "content": "Participants performed resistance exercise. " * 8},
        {"pmid": "456", "title": "Protein dose response",
         "content": "Protein intake per meal was measured in adults. " * 8},
        {"pmid": "789", "title": "Resistance training volume",
         "content": "Training volume was recorded across sessions. " * 8},
    ]
    return {
        "check_ollama": (False, None),
        "retrieve_from_kb": [],
        "gate3_kb_preprocess": ([], {"original": 0, "after_dedup": 0,
                                     "after_screen": 0, "dropped": []}),
        "resolve_pubmed_keywords": (['fixture'], False),
        "search_literature_online": (sources, "fixture"),
        "gate2_topic_filter": (sources, []),
        "supplement_core_evidence": (sources, {"status": "fixture"}),
        "stage2_expand": draft,
        "verify_pmids_in_article": (draft, {"total": 4, "verified": 4, "fake": []}),
        "standardize_references": draft,
    }


@contextlib.contextmanager
def offline(tmp: Path):
    import pipeline_v32 as pipeline
    draft = (AI_SERVICE.parent / "docs" / "samples" / "母稿-增肌蛋白质-修订V3-待审.md").read_text(
        encoding="utf-8")
    stack = contextlib.ExitStack()
    try:
        for name, value in pipeline_doubles(draft).items():
            stack.enter_context(patch.object(pipeline, name, return_value=value))
        stack.enter_context(patch.object(pipeline, "OUTPUT_DIR", str(tmp / "v32")))
        stack.enter_context(patch.object(pipeline.time, "sleep"))
        stack.enter_context(patch.object(pipeline, "call_cloud",
                                         side_effect=AssertionError("unexpected cloud call")))
        stack.enter_context(patch.object(pipeline, "call_ollama",
                                         side_effect=AssertionError("local model unavailable")))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        yield pipeline
    finally:
        stack.close()


def main(out_path: Path) -> dict:
    from agent.team.access_gate import AccessGate, StaticRelationGateway
    from agent.team.roles.content.chain import build_content_dispatcher, run_content_chain

    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        with patch("services.generation_tasks.subprocess.Popen", InlinePopen):
            dispatcher = build_content_dispatcher(
                data_dir=str(tmp / "data"),
                relation_gateway=StaticRelationGateway(confirmed={(101, 202)}),
                daily_token_limit=10_000_000,
            )
            dispatcher.service.poll_interval = 0
            with offline(tmp) as pipeline:
                report = run_content_chain(
                    dispatcher, actor_id=101, subject_id=202,
                    topic="增肌蛋白质", group="健身人群", keywords=[],
                    chain_id="e2e-probe",
                )
                direct = pipeline.run_pipeline("健身人群", "健身人群", "增肌蛋白质", [])

        research = report["outputs"].get("research") or {}
        writing = report["outputs"].get("writing") or {}
        verification = report["outputs"].get("verification") or {}
        direct_binding = direct.get("claim_binding") or {}

        payload = {
            "chain": {
                "status": report["status"],
                "steps": [{key: step.get(key) for key in
                           ("role_id", "task_id", "status", "action", "error_code",
                            "total_tokens", "declared_step_tokens")}
                          for step in report["steps"]],
            },
            "research": {
                "counts": research.get("counts"),
                "literature_sources": research.get("literature_sources"),
                "gaps": len(research.get("gaps") or []),
                "excluded": len(research.get("excluded_sources") or []),
            },
            "writing": writing,
            "verification": {key: verification.get(key) for key in
                             ("counts", "coverage", "hard_fail", "claim_status",
                              "findings_by_severity", "reference_count",
                              "requires_review", "automatic_publication_allowed")},
            "direct": {
                "citation_slots": len(direct.get("citation_slots") or []),
                "claim_counts": direct_binding.get("counts"),
                "coverage": direct_binding.get("coverage"),
                "hard_fail": direct_binding.get("hard_fail"),
                "validation_pass": (direct.get("validation") or {}).get("pass"),
                "article_chars": len(direct.get("article") or ""),
            },
            "compare": {
                "citation_slots_equal": research.get("counts", {}).get("citation_slots")
                == len(direct.get("citation_slots") or []),
                "claim_counts_equal": verification.get("counts") == direct_binding.get("counts"),
                "coverage_equal": verification.get("coverage") == direct_binding.get("coverage"),
                "hard_fail_equal": verification.get("hard_fail") == direct_binding.get("hard_fail"),
                "article_chars_equal": writing.get("article_chars")
                == len(direct.get("article") or ""),
            },
        }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("e2e_probe.json")
    print(json.dumps(main(target), ensure_ascii=False, indent=2))
