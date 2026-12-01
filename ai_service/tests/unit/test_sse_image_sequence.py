# -*- coding: utf-8 -*-
"""D3 收官 · 图片咨询的 SSE 事件序列回归测试（2026-10-16）。

doc/06 §1 D3 验收第 4 条原是「真机发一条带图片的咨询，控制台能看到事件序列」。
浏览器眼睛检查 = 人工步骤；本测试用 TestClient 把**服务端**的事件序列在
网络隔离、零落库的前提下确定性地跑出来，覆盖真机要看的那条链路：

  图片分支（chat.py:524-527, 686-690）：
    thinking(正在生成...) → thinking(正在识别图片内容...) → delta... → done(带 vision)

- 阻断真实视觉 API（_augment_with_vision）、真实编排（orchestrator.chat）、
  真实线程调度（run_in_thread）、真实落库（_ingest_memory / _archive_turn /
  _attach_task_card）—— 全部桩掉，**绝不**写 memories.db / turns.db。
- 仅验证事件名序列、关键文案、图片 meta 随 done 下发、顺序正确、无 error。
"""
import json

import pytest


@pytest.fixture
def stream_app(monkeypatch):
    import routers.chat as chat_mod

    # 1) 视觉识别：不调 DeepSeek，直接返回增强后的文本 + vision meta
    async def fake_vision(msg, images):
        return msg + " [图片已识别]", {
            "model": "deepseek-flash",
            "desc": "一碗米饭配青菜",
            "objects": ["米饭", "青菜"],
        }
    monkeypatch.setattr(chat_mod, "_augment_with_vision", fake_vision)

    # 2) 编排：不跑检索/LLM，返回一段固定回答
    def fake_chat(**kwargs):
        return {
            "response": "基于图片分析：这顿饭主食偏多、蔬菜不足，建议加一份蛋白质。",
            "route": "A", "provider": "deepseek", "mode": "cloud",
            "conversation_id": "c1", "timing_breakdown": {},
        }
    monkeypatch.setattr(chat_mod.orchestrator, "chat", fake_chat)

    # 3) 线程调度：直接同步调用（桩函数本就是 sync）；原调用点是 `await`
    async def fake_run_in_thread(fn, **kw):
        return fn(**kw)
    monkeypatch.setattr(chat_mod, "run_in_thread", fake_run_in_thread)

    # 4) 落库/任务卡全部旁路（零污染）
    monkeypatch.setattr(chat_mod, "_ingest_memory", lambda **kw: None)
    monkeypatch.setattr(chat_mod, "_archive_turn", lambda *a, **kw: None)
    monkeypatch.setattr(chat_mod, "_attach_task_card", lambda r, **kw: r)

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.include_router(chat_mod.router)
    return TestClient(app)


def _collect_events(resp):
    """把 SSE 流解析成 [(event, payload_dict), ...] 列表（沿用前端 sse.ts 口径）。"""
    events = []
    cur_event = None
    for line in resp.iter_lines():
        line = line.strip()
        if line.startswith("event:"):
            cur_event = line[6:].strip()
        elif line.startswith("data:"):
            raw = line[5:].strip()
            try:
                payload = json.loads(raw)
            except Exception:
                payload = {"content": raw}
            if cur_event is not None:
                events.append((cur_event, payload))
    return events


def test_image_consult_emits_full_event_sequence(stream_app):
    # 1x1 透明 PNG（base64），仅用于触发图片分支，不真正解码
    png = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8z8BQ"
           "DwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
    with stream_app.stream(
        "POST", "/api/v1/chat/stream",
        json={"message": "看看这顿饭", "images": [png],
              "user_id": 1, "conversation_id": "c1"},
    ) as resp:
        events = _collect_events(resp)

    names = [e for e, _ in events]
    # 必须有 thinking / delta / done，且不能有 error
    assert "thinking" in names
    assert "delta" in names
    assert "done" in names
    assert "error" not in names

    # 图片分支专属：必须出现「正在识别图片内容...」这条 thinking
    thinking_msgs = [p.get("message", "") for e, p in events if e == "thinking"]
    assert any("正在识别图片内容" in m for m in thinking_msgs), thinking_msgs

    # 顶部 thinking 应早于图片识别 thinking（顺序：生成 → 识别图片 → 回答）
    vision_idx = next(i for i, (e, p) in enumerate(events)
                      if e == "thinking" and "正在识别图片内容" in p.get("message", ""))
    first_delta_idx = next(i for i, (e, _) in enumerate(events) if e == "delta")
    assert vision_idx < first_delta_idx, "图片识别 thinking 必须早于首个 delta"

    # done 事件必须携带 vision meta（证明图片识别结果随回答下发）
    done_payload = next(p for e, p in events if e == "done")
    assert "vision" in done_payload, done_payload.keys()
    assert done_payload["vision"].get("desc") == "一碗米饭配青菜"

    # 至少有一段 delta 文本（打字机）
    delta_text = "".join(p.get("content", "") for e, p in events if e == "delta")
    assert "主食偏多" in delta_text
