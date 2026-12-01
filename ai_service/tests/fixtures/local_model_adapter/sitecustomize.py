# -*- coding: utf-8 -*-
"""执行期本地模型适配器（不是生产代码）。

存在理由：现有母稿链路的写作段（``pipeline_v32.stage2_expand``）固定调用
``call_cloud``，本轮不允许新增付费 API 调用。此适配器只把“写作段的模型传输”
改为本地 Ollama，提示词、母稿格式、固定证据包、绑定、核查与门禁全部保持原样。

边界：
- 只在 ``NUTRIPRO_LOCAL_STAGE2=1`` 时生效；
- 同时清空 ``DEEPSEEK_API_KEY``，确保任何遗漏路径也不会偷偷出网；
- 每次调用写一行 ``adapter-calls.jsonl``，记录标签、模型、提示词/输出字符数。
- 它不修改检索、排序、阈值、金标、绑定或审核规则。
"""
import json
import os
import time
from pathlib import Path

if os.getenv("NUTRIPRO_LOCAL_STAGE2") == "1":
    import pipeline_v32 as _pipeline

    _pipeline.DEEPSEEK_API_KEY = ""
    _out = Path(os.getenv("NUTRIPRO_ADAPTER_OUT") or ".")
    _out.mkdir(parents=True, exist_ok=True)
    _log = _out / "adapter-calls.jsonl"

    def _local_call(prompt, system, tracker, label, temp=0.7, max_tokens=3000):
        started = time.time()
        content = _pipeline.call_ollama(
            prompt, system, _pipeline.OLLAMA_MODEL, tracker, f"local:{label}",
            temp=temp, max_tokens=max_tokens)
        record = {
            "label": label,
            "provider": "ollama",
            "model": _pipeline.OLLAMA_MODEL,
            "prompt_chars": len(prompt or ""),
            "system_chars": len(system or ""),
            "output_chars": len(content or ""),
            "max_tokens": max_tokens,
            "seconds": round(time.time() - started, 2),
            "ok": bool(content),
        }
        with _log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        tracker["stage2_local_calls"] = int(tracker.get("stage2_local_calls") or 0) + 1
        return content

    _pipeline.call_cloud = _local_call
