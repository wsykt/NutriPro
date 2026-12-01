# -*- coding: utf-8 -*-
"""本轮预览的执行期适配器（不修改生产代码）。

启用条件：``NUTRIPRO_CLOUD_PREVIEW=1``。

作用
----
1. 强制走云端：把 ``pipeline_v32.check_ollama`` 置为不可用，避免本地 7B 抢先。
2. 篇幅：本轮预览要求 1000~1500 字，覆盖 ``standard`` 的长度提示。
3. 写作提示补充：只追加口吻、数字可追溯、人群口径、篇幅与开头要求。
4. 逐次云调用记录：模型、输入/输出 token、缓存命中、耗时、输出长度。
5. 研究段相关性/人群过滤（只收紧，不放宽来源资格）：
   - 联网文献标题不含膳食纤维/全谷物/蔬菜/水果等主题锚点则丢弃；
   - 普通成年人选题下丢弃儿童青少年等明确不适用人群的本地片段。

所有改动只在本进程内生效，不写回仓库配置、阈值或证据库。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

if os.getenv("NUTRIPRO_CLOUD_PREVIEW") == "1":
    import pipeline_v32 as _pipeline

    _LOG_DIR = Path(os.getenv("NUTRIPRO_CLOUD_LOG_DIR") or ".")
    _LOG_DIR.mkdir(parents=True, exist_ok=True)
    _LOG = _LOG_DIR / "cloud-calls.jsonl"

    def _append(record: dict) -> None:
        record["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        with _LOG.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    # ---------------- 1) 强制云端 ----------------
    _pipeline.check_ollama = lambda: (False, None)

    # ---------------- 2) 预览篇幅 1000~1500 字 ----------------
    _PREVIEW_POLICY = {
        "instruction": "读者可见正文控制在1000~1500字（不计母稿标签与参考文献），"
                       "严禁为凑字重复；开头必须用一个具体生活场景进入",
        "common": "550~750字",
        "deep": "350~450字",
        "debate": "80~150字",
        "max_tokens": 4200,
    }
    _orig_length_policy = _pipeline.length_policy

    def _length_policy(profile: str = "standard"):
        if str(profile or "standard") == "standard":
            return dict(_PREVIEW_POLICY)
        return _orig_length_policy(profile)

    _pipeline.length_policy = _length_policy

    # ---------------- 3) 写作提示补充 ----------------
    _PREVIEW_RULES = """
【本轮预览补充约束（执行期，不改变证据与门禁）】
A. 以科普作者口吻写作，不得自称“本指南”“本规范”或代表任何机构；不得把来源指南的建议写成对所有人的保证。
B. 正文中的每个数字（克数、比例、次数、时长等）必须能在上方证据清单的具体片段中找到；找不到就改写为无数字表述或删除，不得用常识补数字。
C. 人群口径与来源一致：来源若是成人肥胖/糖尿病食养指南，要明确写出适用人群；不要把这些场景的推荐量直接当成所有普通成年人的通用目标。
D. 读者可见正文控制在1000~1500字；开头用一个具体生活场景进入，不要用定义式或通稿式开头。
E. 不要逐段重复免责声明；适用范围与风险提示在引言或共识正文集中说明一次即可。
"""
    _orig_prompt_rules = _pipeline.build_prompt_rules

    def _build_prompt_rules():
        return _orig_prompt_rules().rstrip() + "\n" + _PREVIEW_RULES.strip() + "\n"

    _pipeline.build_prompt_rules = _build_prompt_rules

    # ---------------- 4) 逐次云调用记录 ----------------
    _orig_settle = _pipeline._settle_attempt

    def _settle_attempt(reservation, usage, *, model, http_status=200,
                        input_key="prompt_tokens", output_key="completion_tokens"):
        usage = usage or {}

        def _int(key):
            try:
                return int(usage.get(key) or 0)
            except (TypeError, ValueError):
                return 0

        _append({
            "event": "usage",
            "model": model,
            "input_tokens": _int(input_key),
            "output_tokens": _int(output_key),
            "cache_hit_tokens": _int("prompt_cache_hit_tokens"),
            "cache_miss_tokens": _int("prompt_cache_miss_tokens"),
            "http_status": http_status,
        })
        return _orig_settle(reservation, usage, model=model,
                            http_status=http_status, input_key=input_key,
                            output_key=output_key)

    _pipeline._settle_attempt = _settle_attempt

    _orig_call_cloud = _pipeline.call_cloud

    def _call_cloud(prompt, system, tracker, label, temp=0.7, max_tokens=3000):
        started = time.time()
        result = _orig_call_cloud(prompt, system, tracker, label,
                                  temp=temp, max_tokens=max_tokens)
        resolved = (tracker.get("resolved_cloud_models") or [None])[-1]
        finish = (tracker.get("cloud_finish_reasons") or [None])[-1]
        _append({
            "event": "call",
            "label": label,
            "requested_model": _pipeline.DEEPSEEK_MODEL,
            "resolved_model": resolved,
            "finish_reason": finish,
            "prompt_chars": len(prompt or ""),
            "system_chars": len(system or ""),
            "max_tokens": max_tokens,
            "output_chars": len(result or ""),
            "seconds": round(time.time() - started, 2),
            "ok": bool(result),
        })
        return result

    _pipeline.call_cloud = _call_cloud

    # ---------------- 5) 研究段相关性/人群过滤 ----------------
    _OFF_POP_TITLE = ("儿童", "青少年", "婴幼儿", "学生", "孕妇", "乳母",
                      "老年", "高龄", "children", "adolescent", "pregnancy",
                      "infant", "elderly")
    _TOPIC_TITLE = ("fiber", "fibre", "whole grain", "wholegrain", "vegetable",
                    "fruit", "legume", "bean", "oat", "barley",
                    "膳食纤维", "纤维", "全谷物", "杂粮", "杂豆",
                    "蔬菜", "水果", "燕麦", "豆类")

    _orig_gate3 = _pipeline.gate3_kb_preprocess

    def _gate3(cards, group):
        kept, report = _orig_gate3(cards, group)
        if str(group or "") not in ("普通人", "普通成年人"):
            return kept, report
        kept = list(kept or [])
        report = dict(report or {})
        dropped = list(report.get("dropped") or [])
        preview_dropped = []
        out = []
        for card in kept:
            title = str(card.get("title") or "")
            if any(word in title for word in _OFF_POP_TITLE):
                preview_dropped.append(title)
                continue
            out.append(card)
        report["dropped"] = dropped
        report["preview_population_filter"] = {
            "kept": len(out),
            "dropped": preview_dropped,
        }
        return out, report

    _pipeline.gate3_kb_preprocess = _gate3

    _orig_gate2 = _pipeline.gate2_topic_filter

    def _gate2(web, group, topic=""):
        kept, dropped = _orig_gate2(web, group, topic=topic)
        dropped = list(dropped or [])
        out = []
        for item in kept or []:
            title = str(item.get("title") or "")
            low = title.lower()
            reason = None
            if (str(group or "") in ("普通人", "普通成年人")
                    and any(word in title for word in _OFF_POP_TITLE)):
                reason = "preview_population_out_of_scope"
            elif not any(anchor in low for anchor in _TOPIC_TITLE):
                reason = "preview_topic_anchor_absent_in_title"
            if reason:
                dropped.append({
                    "id": item.get("id") or item.get("pmid") or "",
                    "title": title,
                    "reason": reason,
                })
                continue
            out.append(item)
        return out, dropped

    _pipeline.gate2_topic_filter = _gate2
