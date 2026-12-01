# -*- coding: utf-8 -*-
"""删除性验证探针：**只 import 现有 pipeline**，不 import 本组任何模块。

用途：在把 ``agent/team/roles/content`` 整个目录移走前后各跑一次，比较输出。
若两次结果一致，说明原有文章生成链路不依赖新目录。

用法：``python direct_pipeline_probe.py <out.json>``（需在 ai_service 下、
``PYTHONPATH`` 指向 ai_service）。外部模型与文献检索仍用离线替身，
边界与正式测试一致。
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

AI_SERVICE = Path(os.getenv("AI_SERVICE_ROOT") or Path(__file__).resolve().parents[5])
if str(AI_SERVICE) not in sys.path:
    sys.path.insert(0, str(AI_SERVICE))


def run_probe(out_path: Path) -> dict:
    import pipeline_v32 as pipeline

    draft = (AI_SERVICE.parent / "docs" / "samples" / "母稿-增肌蛋白质-修订V3-待审.md").read_text(
        encoding="utf-8")
    sources = [
        {"pmid": "123", "title": "Protein exercise",
         "content": "Participants performed resistance exercise. " * 8},
        {"pmid": "456", "title": "Protein dose response",
         "content": "Protein intake per meal was measured in adults. " * 8},
        {"pmid": "789", "title": "Resistance training volume",
         "content": "Training volume was recorded across sessions. " * 8},
    ]
    doubles = {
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
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
        for name, value in doubles.items():
            stack.enter_context(patch.object(pipeline, name, return_value=value))
        stack.enter_context(patch.object(pipeline, "OUTPUT_DIR", tmp))
        stack.enter_context(patch.object(pipeline.time, "sleep"))
        stack.enter_context(patch.object(pipeline, "call_cloud",
                                         side_effect=AssertionError("unexpected cloud call")))
        stack.enter_context(patch.object(pipeline, "call_ollama",
                                         side_effect=AssertionError("local model unavailable")))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        result = pipeline.run_pipeline("健身人群", "健身人群", "增肌蛋白质", [])

    binding = result["claim_binding"]
    digest = {
        "pipeline_version": result.get("pipeline_version"),
        "citation_slots": len(result.get("citation_slots") or []),
        "claim_counts": binding.get("counts"),
        "coverage": binding.get("coverage"),
        "hard_fail": binding.get("hard_fail"),
        "validation_pass": (result.get("validation") or {}).get("pass"),
        "article_chars": len(result.get("article") or ""),
        "article_head": (result.get("article") or "")[:40],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(digest, ensure_ascii=False, indent=2), encoding="utf-8")
    return digest


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("direct_probe.json")
    print(json.dumps(run_probe(target), ensure_ascii=False, indent=2))
