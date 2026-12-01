# -*- coding: utf-8 -*-
"""Prompt 层即时回滚：复用 prompts/registry 的覆盖目录机制。

registry 的回滚原理（见 prompts/registry.py）：
- 往 PROMPT_OVERRIDES_DIR 放 ``{func_type}.{mode}.json`` 即可替换模板；
- 把 percent 改成 0 或**删掉文件**就是回滚到代码基线，全程免发版；
- PROMPT_CANARY_JSON 用环境变量指定灰度，本模块不改它（留给部署侧）。

本模块是**底层原语**（写文件 + reload），不再直接挂在路由上。所有 HTTP 写入
都必须经过 ``generations/prompt_control.py`` 的"请求 → 人工批准 → 生效 → 回退"，
否则就是无审批直写。当前唯一调用 ``write_override`` 的旁路是 ``prompt_control``。
"""

import json
import os
from typing import Any, Dict, List, Optional

from config.settings import settings
import logging

logger = logging.getLogger(__name__)


def _overrides_dir() -> str:
    return getattr(settings, "PROMPT_OVERRIDES_DIR", "./prompts/overrides")


def _safe_filename(func_type: str, mode: str) -> Optional[str]:
    """文件名约定 ``{func_type}.{mode}.json``；校验避免路径穿越。"""
    if not func_type or not mode:
        return None
    if "/" in func_type or "/" in mode or "\\" in func_type or "\\" in mode:
        return None
    # mode 归一（与 registry 一致：local->rewrite, high_performance->cloud ...）
    from prompts.registry import normalize_mode

    mode = normalize_mode(mode)
    return f"{func_type}.{mode}.json"


def override_path(func_type: str, mode: str) -> Optional[str]:
    """覆盖文件的路径；func_type/mode 非法时返回 None。

    供受控写入层（``generations.prompt_control``）在写前记录"是否已存在文件"，
    避免它去碰本模块的私有函数。
    """
    fname = _safe_filename(func_type, mode)
    if not fname:
        return None
    return os.path.join(_overrides_dir(), fname)


def write_override(func_type: str, mode: str, text: str,
                   version: Optional[str] = None,
                   percent: int = 0, enabled: bool = True) -> Dict[str, Any]:
    """写一个 prompt 覆盖文件（roll-forward / 即时灰度）。

    返回 {file, overrides_loaded, action}；写完后调用 registry.reload()
    使覆盖立即生效（免发版）。
    """
    fname = _safe_filename(func_type, mode)
    if not fname:
        raise ValueError("func_type/mode 非法（不允许为空或含路径分隔符）")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text 必填且非空")
    directory = _overrides_dir()
    os.makedirs(directory, exist_ok=True)
    payload = {
        "text": text,
        "enabled": enabled,
        "percent": int(percent or 0),
    }
    if version:
        payload["version"] = version
    path = os.path.join(directory, fname)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    # 免发版生效：reload 覆盖目录
    from prompts.registry import reload_overrides

    loaded = reload_overrides()
    return {"file": path, "overrides_loaded": loaded, "action": "written"}


def remove_override(func_type: str, mode: str) -> Dict[str, Any]:
    """删除覆盖文件 = 回滚到代码基线（roll-back，免发版）。"""
    fname = _safe_filename(func_type, mode)
    if not fname:
        raise ValueError("func_type/mode 非法")
    directory = _overrides_dir()
    path = os.path.join(directory, fname)
    existed = os.path.isfile(path)
    if existed:
        os.remove(path)
        from prompts.registry import reload_overrides

        loaded = reload_overrides()
    else:
        loaded = 0
    return {"file": path, "existed": existed, "removed": existed,
            "overrides_loaded": loaded, "action": "removed"}


def list_overrides() -> List[Dict[str, Any]]:
    """列出当前所有覆盖文件（不含 PROMPT_CANARY_JSON 环境变量里的灰度）。"""
    directory = _overrides_dir()
    items: List[Dict[str, Any]] = []
    if not os.path.isdir(directory):
        return items
    for fname in sorted(os.listdir(directory)):
        if not fname.endswith(".json"):
            continue
        path = os.path.join(directory, fname)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
            items.append({
                "file": fname,
                "func_type": fname[:-5].split(".")[0],
                "version": payload.get("version"),
                "percent": payload.get("percent", 0),
                "enabled": payload.get("enabled", True),
                "readable": True,
            })
        except Exception:
            logger.debug("prompt 文件不可读")
            items.append({"file": fname, "readable": False})
    return items
