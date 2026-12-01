# -*- coding: utf-8 -*-
"""Prompt 注册表单测（版本派生 / 灰度 / 免发版回滚）。

核心不变量：
1. **版本号由内容派生** —— 改内容必然改版本，不依赖人记得手动 +1；
2. **灰度分桶必须稳定** —— 同一用户不能在两版之间跳来跳去，否则灰度数据无法解释；
3. **回滚是文件操作** —— 把 percent 归零或删文件即回滚，不需要重新发版。
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from prompts import prompt_registry as reg  # noqa: E402
from prompts.registry import PromptRegistry, content_version, normalize_mode, user_bucket  # noqa: E402


# ----------------------------------------------------------------------
# 版本派生
# ----------------------------------------------------------------------

def test_content_version_is_stable_and_content_derived():
    a = content_version("你好，世界")
    b = content_version("你好，世界")
    c = content_version("你好，世界。")
    assert a == b, "同内容必须同版本"
    assert a != c, "内容变化必须换版本 —— 否则版本号没有意义"
    assert a.startswith("h")


def test_content_version_reflects_whitespace_change():
    """哪怕只改一个空格也应换版本：prompt 的空白会影响模型输出。"""
    assert content_version("A B") != content_version("A  B")


# ----------------------------------------------------------------------
# mode 归一
# ----------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("cloud", "cloud"), ("Cloud", "cloud"), ("high_performance", "cloud"),
    ("c", "cloud"), ("local", "rewrite"), ("normal", "rewrite"),
    ("a", "rewrite"), (None, "cloud"), ("", "cloud"),
])
def test_normalize_mode(raw, expected):
    assert normalize_mode(raw) == expected


# ----------------------------------------------------------------------
# 分桶稳定性
# ----------------------------------------------------------------------

def test_user_bucket_is_deterministic_and_bounded():
    for uid in (1, 2, 999, "abc"):
        value = user_bucket(uid, salt="qa.cloud")
        assert 0 <= value < 100
        assert value == user_bucket(uid, salt="qa.cloud")


def test_user_bucket_salt_separates_entries():
    """不同功能应独立分桶，否则一个小流量功能的灰度比例会与另一个耦合。"""
    buckets_qa = {user_bucket(i, salt="qa.cloud") for i in range(200)}
    buckets_report = {user_bucket(i, salt="report.cloud") for i in range(200)}
    assert buckets_qa != buckets_report


# ----------------------------------------------------------------------
# 解析：无覆盖时退化为基础版本
# ----------------------------------------------------------------------

def test_base_variant_matches_source_template():
    r = PromptRegistry(overrides_dir="")
    variant = r.resolve("qa", "cloud")
    assert variant is not None
    assert variant.source == "code"
    assert variant.version == content_version(variant.text)


def test_unknown_func_type_returns_none():
    assert PromptRegistry(overrides_dir="").resolve("no_such_func", "cloud") is None


# ----------------------------------------------------------------------
# 覆盖文件：灰度与回滚
# ----------------------------------------------------------------------

def _write_override(directory, func_type, mode, text, percent=0, version=None, enabled=True):
    payload = {"text": text, "percent": percent}
    if version:
        payload["version"] = version
    if not enabled:
        payload["enabled"] = False
    path = os.path.join(str(directory), f"{func_type}.{mode}.json")
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
    return path


def test_override_with_full_percent_becomes_default(tmp_path):
    _write_override(tmp_path, "qa", "cloud", "新模板内容", percent=100, version="v2")
    r = PromptRegistry(overrides_dir=str(tmp_path))
    variant = r.resolve("qa", "cloud", user_id=12345)
    assert variant.version == "v2"
    assert variant.text == "新模板内容"


def test_rollback_by_zeroing_percent(tmp_path):
    """把 percent 归零即回滚到代码基线 —— 这是「不发版回滚」的核心。"""
    path = _write_override(tmp_path, "qa", "cloud", "新模板内容", percent=100, version="v2")
    r = PromptRegistry(overrides_dir=str(tmp_path))
    assert r.resolve("qa", "cloud").version == "v2"

    _write_override(tmp_path, "qa", "cloud", "新模板内容", percent=0, version="v2")
    r.reload()
    # 无 user_id 时不分桶 → 回到基础版本
    base_version = content_version(r.base_variant("qa", "cloud").text)
    assert r.resolve("qa", "cloud").version == base_version
    assert os.path.exists(path)


def test_rollback_by_disabling_override(tmp_path):
    _write_override(tmp_path, "qa", "cloud", "新模板内容", percent=100, version="v2")
    r = PromptRegistry(overrides_dir=str(tmp_path))
    assert r.resolve("qa", "cloud").version == "v2"

    _write_override(tmp_path, "qa", "cloud", "新模板内容", percent=100,
                    version="v2", enabled=False)
    assert r.reload() == 0
    assert r.resolve("qa", "cloud").source == "code"


def test_canary_splits_traffic_deterministically(tmp_path):
    """percent=50 时，应有一部分用户走新版、一部分走旧版，且划分稳定。"""
    _write_override(tmp_path, "qa", "cloud", "灰度模板", percent=50, version="v2")
    r = PromptRegistry(overrides_dir=str(tmp_path))

    versions = {uid: r.resolve("qa", "cloud", user_id=uid).version for uid in range(400)}
    on_canary = sum(1 for v in versions.values() if v == "v2")

    assert 0 < on_canary < 400, "灰度必须真的分流，不能全走一边"
    assert 120 < on_canary < 280, f"50% 灰度的实际占比偏离过大: {on_canary}/400"
    # 稳定性：同一 user_id 重复解析结果必须一致
    for uid in (0, 7, 123, 399):
        assert r.resolve("qa", "cloud", user_id=uid).version == versions[uid]


def test_no_user_id_skips_canary(tmp_path):
    """没有 user_id 时无法稳定分桶，应直接走基础版本（而不是随机挑一个）。"""
    _write_override(tmp_path, "qa", "cloud", "灰度模板", percent=50, version="v2")
    r = PromptRegistry(overrides_dir=str(tmp_path))
    assert r.resolve("qa", "cloud", user_id=None).source == "code"


def test_canary_from_settings_json(tmp_path):
    """覆盖文件不带 percent 时，可完全由 PROMPT_CANARY_JSON 控制。"""
    _write_override(tmp_path, "qa", "cloud", "灰度模板", percent=0, version="v2")
    r = PromptRegistry(
        overrides_dir=str(tmp_path),
        canary={"qa": {"cloud": {"version": "v2", "percent": 100}}},
    )
    assert r.resolve("qa", "cloud").version == "v2"


def test_bad_override_filename_is_ignored(tmp_path):
    with open(os.path.join(str(tmp_path), "malformed.json"), "w", encoding="utf-8") as handle:
        json.dump({"text": "x"}, handle)
    r = PromptRegistry(overrides_dir=str(tmp_path))
    assert r.reload() == 0
    assert r.resolve("qa", "cloud").source == "code"


def test_override_without_text_is_ignored(tmp_path):
    with open(os.path.join(str(tmp_path), "qa.cloud.json"), "w", encoding="utf-8") as handle:
        json.dump({"percent": 100}, handle)
    r = PromptRegistry(overrides_dir=str(tmp_path))
    assert r.reload() == 0


def test_override_version_defaults_to_content_hash(tmp_path):
    _write_override(tmp_path, "qa", "cloud", "某模板", percent=100)
    r = PromptRegistry(overrides_dir=str(tmp_path))
    variant = r.resolve("qa", "cloud")
    assert variant.version == content_version("某模板")


def test_active_versions_covers_all_entries():
    versions = PromptRegistry(overrides_dir="").active_versions()
    from prompts import CLOUD_PROMPTS, REWRITE_PROMPTS
    for func_type in CLOUD_PROMPTS:
        assert f"{func_type}.cloud" in versions
    for func_type in REWRITE_PROMPTS:
        assert f"{func_type}.rewrite" in versions


# ----------------------------------------------------------------------
# trace 埋点（版本号必须能被观测到）
# ----------------------------------------------------------------------

def test_get_prompt_publishes_version_to_trace(monkeypatch):
    captured = {}

    def fake_add_trace_fields(**fields):
        captured.update(fields)

    import observability
    monkeypatch.setattr(observability, "add_trace_fields", fake_add_trace_fields)

    text = reg.get("qa", "cloud")
    assert text
    assert captured.get("prompt_version"), "prompt_version 必须被写入 trace，否则版本无从追溯"
    assert captured.get("mode") == "cloud"


def test_get_prompt_outside_request_context_is_safe():
    """离线评测 / 后台线程直接调用不得抛异常。"""
    assert reg.get("qa", "cloud") is not None
    assert reg.version("qa", "cloud") != ""
