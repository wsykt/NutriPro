# -*- coding: utf-8 -*-
"""覆盖文件校验（门禁的第一道，纯本地、毫秒级）。

为什么需要独立一层：``prompts/overrides/*.json`` 目前**没有任何测试覆盖**
（``test_prompts_consistency`` 只校验代码里的基线模板）。一个写错占位符的
覆盖文件会导致线上 ``.format()`` 抛 KeyError → 500，而单测全绿。

本模块把"覆盖文件自身是否合法"变成可执行断言，门禁必须先过这一关。
"""

import json
import os
from typing import Dict, List, Tuple

from evolution.proposer import allowed_targets, baseline_text, placeholders


def verify_text(func_type: str, mode: str, text: str) -> List[str]:
    """校验一段候选模板；返回问题列表（空 = 通过）。"""
    problems: List[str] = []
    if not text or not text.strip():
        return ["模板为空"]
    try:
        base = baseline_text(func_type, mode)
    except Exception as e:
        return [f"目标不存在：{e}"]

    missing = placeholders(base) - placeholders(text)
    extra = placeholders(text) - placeholders(base)
    if missing:
        problems.append(f"缺少占位符 {sorted(missing)}（运行时会 KeyError）")
    if extra:
        problems.append(f"多出占位符 {sorted(extra)}（调用方不会传）")

    # 真正格式化一次：捕获括号不配平、格式说明符非法等
    try:
        text.format(**{p: "x" for p in placeholders(text)})
    except Exception as e:
        problems.append(f"格式化失败：{type(e).__name__}: {e}")
    return problems


def verify_override_files(overrides_dir: str) -> Tuple[bool, List[str]]:
    """扫描目录下所有 ``*.json`` 覆盖文件。

    返回 ``(ok, messages)``。不存在的目录视为通过（没有覆盖就是全基线）。
    """
    if not overrides_dir or not os.path.isdir(overrides_dir):
        return True, ["覆盖目录不存在（按全基线处理）"]

    targets = allowed_targets()
    messages: List[str] = []
    ok = True
    for name in sorted(os.listdir(overrides_dir)):
        if not name.endswith(".json"):
            continue
        path = os.path.join(overrides_dir, name)
        stem = name[:-5]
        if "." not in stem:
            ok = False
            messages.append(f"{name}: 文件名应为 {{func_type}}.{{mode}}.json")
            continue
        func_type, mode = stem.rsplit(".", 1)
        if mode not in targets.get(func_type, set()):
            ok = False
            messages.append(f"{name}: 目标不在白名单（{func_type}.{mode}）")
            continue
        try:
            with open(path, encoding="utf-8") as f:
                obj = json.load(f)
        except Exception as e:
            ok = False
            messages.append(f"{name}: JSON 解析失败 {e}")
            continue
        if not isinstance(obj, dict):
            ok = False
            messages.append(f"{name}: 顶层必须是 JSON 对象")
            continue
        enabled = obj.get("enabled", True)
        percent = obj.get("percent", 100)
        # 未启用/未生效的文件不必校验文本（但仍是合法文件）
        if enabled is False or int(percent or 0) <= 0:
            messages.append(f"{name}: 已停用（跳过文本校验）")
            continue
        problems = verify_text(func_type, mode, str(obj.get("text") or ""))
        if problems:
            ok = False
            messages.append(f"{name}: " + "；".join(problems))
        else:
            messages.append(f"{name}: OK")
    return ok, messages


def runtime_smoke(func_type: str, mode: str, user_id: int = 1) -> Tuple[bool, str]:
    """走真实取用链路取一次模板并格式化（验证 registry 能读、能渲）。"""
    try:
        from prompts import get_prompt
        tmpl = get_prompt(func_type, mode=mode, user_id=user_id)
        if not tmpl:
            return False, f"{func_type}.{mode} 取不到模板"
        tmpl.format(**{p: "x" for p in placeholders(tmpl)})
        return True, "OK"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"
