# -*- coding: utf-8 -*-
"""P04 内容链模型替身（只在测试子进程里生效）。

触发条件：``NUTRIPRO_CONTENT_DOUBLES=1``。通过 ``PYTHONPATH`` 注入本目录，
Python 启动时会自动 import ``sitecustomize``，因此真实
``agent.team.roles.content.runner`` 子进程仍按原入口运行，只是在外部边界
（Chroma / 联网检索 / Ollama / 云端模型）换成确定性夹具。

真实编排、闸门、证据包、claim ledger、结果落盘都不替换。
"""

from __future__ import annotations

import os
import time
import types


def _fixture_sources():
    # 正文必须明显长于 services.article_evidence 的最小内容阈值（100 个非空白字符），
    # 否则写作阶段会把夹具判成 insufficient_content，正常路径就永远产不出候选。
    body = (
        "阻力训练人群在能量充足的前提下提高蛋白质摄入，有助于维持正氮平衡并支持"
        "肌肉蛋白合成。训练后的蛋白质补充时机与全天总量同样重要，但单次剂量不应"
        "替代全天摄入。系统性综述提示，在总能量与总蛋白达标时，训练后较早补充与"
        "较晚补充之间的差异很小；把注意力放在每天是否吃够、每餐是否分配到足量"
        "优质蛋白，比追逐某个时间窗更实际。对普通健身人群，循序渐进地增加摄入、"
        "同时观察体重与训练表现的变化，比一次性大幅改动更容易坚持。本文只讨论"
        "一般性营养原则，不构成个体化医疗建议。"
    )
    return [
        {
            "source_id": "PMID:111",
            "pmid": "111",
            "title": "Protein intake and resistance training adaptation",
            "authors": "Fixture A",
            "journal": "Fixture Journal",
            "pubdate": "2024",
            "content": body,
            "url": "https://pubmed.ncbi.nlm.nih.gov/111/",
        },
        {
            "source_id": "PMID:222",
            "pmid": "222",
            "title": "Post-exercise protein timing in resistance training",
            "authors": "Fixture B",
            "journal": "Fixture Journal",
            "pubdate": "2023",
            "content": body,
            "url": "https://pubmed.ncbi.nlm.nih.gov/222/",
        },
    ]


def _draft():
    path = os.environ.get("NUTRIPRO_CONTENT_DRAFT") or ""
    if path and os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    return (
        "# 增肌期蛋白质摄入\n\n"
        "力量训练人群应保证充足蛋白质摄入[1]。训练后补充优质蛋白有助于"
        "肌肉蛋白合成[2]。本文不构成个体化医疗建议。\n"
    )


def _install() -> None:
    if os.environ.get("NUTRIPRO_CONTENT_DOUBLES") != "1":
        return
    try:
        import pipeline_v32 as pipeline
    except Exception:  # noqa: BLE001 - 替身失败不能让子进程无声继续
        raise

    no_evidence = os.environ.get("NUTRIPRO_CONTENT_NO_EVIDENCE") == "1"
    sources = [] if no_evidence else _fixture_sources()

    # 外部模型边界：任何真实调用都必须显式失败，避免测试偷偷产生费用。
    def _model_forbidden(*_args, **_kwargs):
        raise RuntimeError("p04_model_double_forbidden")

    pipeline.check_ollama = lambda *_a, **_k: (False, None)
    pipeline.call_ollama = _model_forbidden
    pipeline.call_cloud = _model_forbidden
    pipeline.OUTPUT_DIR = os.environ.get("NUTRIPRO_CONTENT_OUT") or os.getcwd()

    def _stage2(*_args, **_kwargs):
        marker = os.environ.get("NUTRIPRO_STAGE2_MARKER")
        if marker:
            with open(marker, "a", encoding="utf-8") as fh:
                fh.write("stage2\n")
        delay = float(os.environ.get("NUTRIPRO_STAGE2_SLEEP") or 0)
        if delay > 0:
            time.sleep(delay)
        return _draft()

    pipeline.stage2_expand = _stage2
    # PMID 校验报告的键必须与 pipeline_v32 真实返回值一致（缺 "fake" 会在
    # 汇总阶段 KeyError，表现为 STEP_ADAPTER_FAILED "'fake'"）。
    pipeline.verify_pmids_in_article = (
        lambda article, *_a, **_k: (article, {
            "total": 0, "verified": 0, "fake": [],
            "cleaned": False, "second_check": 0}))
    pipeline.standardize_references = lambda article, *_a, **_k: article
    pipeline.time = types.SimpleNamespace(
        sleep=lambda *_a, **_k: None,
        time=time.time,
        monotonic=time.monotonic,
        strftime=time.strftime,
    )

    # 检索与文献边界：返回固定夹具，不连 Chroma / 不连外网。
    pipeline.retrieve_from_kb = lambda *_a, **_k: []
    pipeline.resolve_pubmed_keywords = lambda *_a, **_k: (["fixture"], False)
    pipeline.search_literature_online = (
        lambda *_a, **_k: (list(sources), "fixture" if sources else ""))
    pipeline.gate2_topic_filter = (
        lambda rows, *_a, **_k: (list(rows), []))
    pipeline.gate3_kb_preprocess = (
        lambda cards, *_a, **_k: (list(cards), {
            "original": len(cards), "after_dedup": len(cards),
            "after_screen": len(cards), "dropped": []}))
    pipeline.supplement_core_evidence = (
        lambda records, *_a, **_k: (list(records), {
            "requested_pmids": [], "status": "not_needed", "added": 0,
            "medical_review_complete": False}))
    pipeline.literature_content_issue = lambda *_a, **_k: None
    pipeline.filter_for_article = (
        lambda records, *_a, **_k: (list(records), {"dropped": []}))

    try:
        import services.article_materials as materials
        materials.filter_for_article = pipeline.filter_for_article
    except Exception:  # noqa: BLE001
        pass


_install()
