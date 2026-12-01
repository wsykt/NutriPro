"""独立评测集（受控自优化的评测侧）。

本目录**不属于**被评测对象：候选修复只能声明参数，评测断言、用例、阈值
都在这里由人工维护并通过 ``eval-lock.json`` 固定 SHA-256。
"""

from __future__ import annotations
