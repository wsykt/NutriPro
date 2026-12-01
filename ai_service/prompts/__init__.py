"""提示词模板包（A/C 双模式）。

架构收敛：prompt 模板从 services/mode_router.py 拆出，作为独立数据模块与
调度逻辑解耦。修改任一功能的 prompt 只需改本包对应文件：
- rewrite.py  → A 方案（本地模板改写）
- cloud.py    → C 方案（云端直出）

**取用模板请统一走 ``get_prompt``**（而非直接读 ``CLOUD_PROMPTS`` 字典）：

    from prompts import get_prompt
    template = get_prompt("qa", mode="cloud", user_id=user_id)

注册表负责版本派生（内容哈希）、灰度选择、覆盖文件替换，
并自动把本次使用的 ``prompt_version`` 写入 trace。
直接读字典会绕过版本化 —— 那样 trace 里的 prompt_version 永远是空的。

注意：本包必须保持零运行时依赖（仅标准库），以便独立单测与审查。
"""

from prompts.rewrite import REWRITE_PROMPTS
from prompts.cloud import CLOUD_PROMPTS
from prompts.registry import (
    PromptRegistry,
    PromptVariant,
    content_version,
    get_prompt,
    normalize_mode,
    prompt_registry,
    prompt_version,
    reload_overrides,
    user_bucket,
)

__all__ = [
    "REWRITE_PROMPTS",
    "CLOUD_PROMPTS",
    "prompt_registry",
    "PromptRegistry",
    "PromptVariant",
    "get_prompt",
    "prompt_version",
    "reload_overrides",
    "content_version",
    "normalize_mode",
    "user_bucket",
]
