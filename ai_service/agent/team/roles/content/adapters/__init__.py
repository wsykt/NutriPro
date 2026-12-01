# -*- coding: utf-8 -*-
"""适配器公共输出信封。

三个适配器返回同一种结构，runner 只认这个结构：
``{"role_id": str, "output": dict, "usage": {"tokens": int, "calls": int}, "notes": [str]}``。

``usage`` 是本次适配器**实际发起**的模型用量（没有模型调用就是 0），
runner 用它结算预扣；预扣上限来自配置的 ``budget.max_tokens``。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def envelope(role_id: str, output: Dict[str, Any], *, tokens: int = 0,
             calls: int = 0, notes: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "role_id": role_id,
        "output": output,
        "usage": {"tokens": max(0, int(tokens)), "calls": max(0, int(calls))},
        "notes": list(notes or []),
    }
