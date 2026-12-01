# -*- coding: utf-8 -*-
"""Prompt 注册表：版本化 + 灰度 + 免发版回滚。

为什么 prompt 需要版本号
------------------------
传统应用改坏了编译不过，**AI 应用改坏了照样 200 OK，只是答案悄悄变差**。
prompt 因此不是"配置"，而是**代码的一部分** —— 它必须有版本、有评测、有灰度、有回滚。

改造前的状态：``prompts/cloud.py`` 与 ``prompts/rewrite.py`` 是**无版本的硬编码常量**。
改一个模板就是全量上线；出问题只能重新发版，而且**不知道退回哪个版本才对**。
``observability/trace.py`` 里早已建好 ``prompt_version`` 列 —— 但**没有任何生产者**，
字段一直是空的。本模块就是那个生产者。

版本标识
--------
**版本号由内容哈希自动派生**（``h<sha1前10位>``），而不是人工维护的 ``v1`` / ``v2``：

- 改了模板内容 → 版本号自动变，不需要记得手动 +1（人一定会忘）；
- 相同内容 → 相同版本号，跨环境可比对；
- 覆盖文件可显式指定 ``version`` 字段，用于给灰度中的版本起一个人类可读的名字。

灰度与回滚
----------
两个机制互补：

1. **覆盖文件**（``PROMPT_OVERRIDES_DIR``）：往目录里放 ``{func_type}.{mode}.json``
   即可替换模板。文件里的 ``percent`` 字段决定灰度比例 ——
   **把 percent 改成 0 或删掉文件就是回滚，全程不需要重新发版**。
2. **灰度配置**（``PROMPT_CANARY_JSON``）：不改文件，用环境变量指定
   ``{"qa": {"cloud": {"version": "v2", "percent": 10}}}``，便于在部署侧临时调整。

分桶方式：``sha1(f"{user_id}") % 100`` —— 同一用户始终落在同一档
（否则用户会看到同一问题在两个版本间跳变）。无 user_id 时恒取基础版本。
"""

import hashlib
import json
import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from prompts.cloud import CLOUD_PROMPTS
from prompts.rewrite import REWRITE_PROMPTS

logger = logging.getLogger(__name__)

# 模板来源：mode → 模板字典
_BASE_SOURCES: Dict[str, Dict[str, str]] = {
    "cloud": CLOUD_PROMPTS,
    "rewrite": REWRITE_PROMPTS,
}

# mode 别名归一：调用方传 local / high_performance 等语义名也应对应到正确模板
_MODE_ALIASES = {
    "cloud": "cloud",
    "high_performance": "cloud",
    "c": "cloud",
    "rewrite": "rewrite",
    "local": "rewrite",
    "normal": "rewrite",
    "a": "rewrite",
}


def normalize_mode(mode: Optional[str]) -> str:
    return _MODE_ALIASES.get((mode or "cloud").strip().lower(), "cloud")


def content_version(text: str) -> str:
    """由模板内容派生版本号（``h`` + sha1 前 10 位）。"""
    digest = hashlib.sha1((text or "").encode("utf-8")).hexdigest()
    return f"h{digest[:10]}"


def user_bucket(user_id: Any, salt: str = "") -> int:
    """把 user_id 稳定映射到 [0, 100) 的桶。

    必须稳定：同一用户不能今天走新版、明天走旧版 —— 那会让灰度数据无法解释。
    """
    key = f"{salt}:{user_id}".encode("utf-8")
    return int(hashlib.sha1(key).hexdigest()[:8], 16) % 100


@dataclass(frozen=True)
class PromptVariant:
    """一个具体的模板版本。"""

    func_type: str
    mode: str
    version: str
    text: str
    source: str = "code"     # code / override
    percent: int = 0         # 灰度比例（0 表示仅作为基础版本或未启用）

    def to_dict(self) -> Dict[str, Any]:
        return {
            "func_type": self.func_type,
            "mode": self.mode,
            "version": self.version,
            "source": self.source,
            "percent": self.percent,
        }


class PromptRegistry:
    """模板解析、版本派生、灰度选择。"""

    def __init__(self, overrides_dir: Optional[str] = None,
                 canary: Optional[Dict[str, Any]] = None):
        self._overrides_dir = overrides_dir
        self._canary = canary if canary is not None else {}
        self._overrides: Dict[str, List[PromptVariant]] = {}
        self._loaded = False

    # ------------------------------------------------------------------
    # 配置装载
    # ------------------------------------------------------------------
    @staticmethod
    def _settings():
        try:
            from config.settings import settings
            return settings
        except Exception:  # pragma: no cover
            return None

    def _dir(self) -> str:
        if self._overrides_dir:
            return self._overrides_dir
        cfg = self._settings()
        return getattr(cfg, "PROMPT_OVERRIDES_DIR", "./prompts/overrides")

    def _canary_config(self) -> Dict[str, Any]:
        if self._canary:
            return self._canary
        cfg = self._settings()
        raw = getattr(cfg, "PROMPT_CANARY_JSON", "") or ""
        if not raw.strip():
            return {}
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except Exception as e:
            logger.warning("[prompts] PROMPT_CANARY_JSON 解析失败（已忽略）: %s", e)
            return {}

    def reload(self) -> int:
        """重新扫描覆盖目录；返回加载到的覆盖文件数。

        这是**免发版回滚**的基础：改完文件调用一次 reload 即可生效。
        """
        directory = self._dir()
        overrides: Dict[str, List[PromptVariant]] = {}
        if directory and os.path.isdir(directory):
            for filename in sorted(os.listdir(directory)):
                if not filename.endswith(".json"):
                    continue
                path = os.path.join(directory, filename)
                variant = self._load_override_file(path, filename)
                if variant is None:
                    continue
                overrides.setdefault(f"{variant.func_type}|{variant.mode}", []).append(variant)
        self._overrides = overrides
        self._loaded = True
        count = sum(len(v) for v in overrides.values())
        if count:
            logger.info("[prompts] 已加载 %d 个模板覆盖（目录 %s）", count, directory)
        return count

    @staticmethod
    def _load_override_file(path: str, filename: str) -> Optional[PromptVariant]:
        """文件名约定：``{func_type}.{mode}.json``。"""
        stem = filename[:-5]
        parts = stem.split(".")
        if len(parts) != 2:
            logger.warning("[prompts] 覆盖文件名不符合 {func_type}.{mode}.json：%s", filename)
            return None
        func_type, mode = parts[0], normalize_mode(parts[1])
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except Exception as e:
            logger.warning("[prompts] 覆盖文件读取失败 %s: %s", filename, e)
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
            logger.warning("[prompts] 覆盖文件缺少 text 字段：%s", filename)
            return None
        if payload.get("enabled", True) is False:
            return None
        text = payload["text"]
        return PromptVariant(
            func_type=func_type,
            mode=mode,
            version=str(payload.get("version") or content_version(text)),
            text=text,
            source="override",
            percent=int(payload.get("percent", 0) or 0),
        )

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            self.reload()

    # ------------------------------------------------------------------
    # 解析
    # ------------------------------------------------------------------
    def base_variant(self, func_type: str, mode: str) -> Optional[PromptVariant]:
        template = _BASE_SOURCES.get(mode, {}).get(func_type)
        if not template:
            return None
        return PromptVariant(
            func_type=func_type, mode=mode,
            version=content_version(template), text=template, source="code",
        )

    def overrides_for(self, func_type: str, mode: str) -> List[PromptVariant]:
        self._ensure_loaded()
        return list(self._overrides.get(f"{func_type}|{mode}", []))

    def _percent_for(self, variant: PromptVariant) -> int:
        """覆盖文件的 percent 优先，其次查灰度配置。"""
        if variant.percent > 0:
            return variant.percent
        config = self._canary_config()
        entry = (config.get(variant.func_type) or {})
        entry = entry.get(variant.mode) if isinstance(entry, dict) else None
        if isinstance(entry, dict):
            # 支持 {"version": "x", "percent": 10} 与 {"x": 10} 两种写法
            if entry.get("version") == variant.version:
                return int(entry.get("percent", 0) or 0)
            if variant.version in entry:
                return int(entry.get(variant.version) or 0)
        return 0

    def resolve(self, func_type: str, mode: str = "cloud",
                user_id: Any = None) -> Optional[PromptVariant]:
        """选出该请求实际使用的模板版本。

        优先级：全量覆盖（percent ≥ 100） > 灰度命中 > 代码基础版本。
        """
        mode = normalize_mode(mode)
        base = self.base_variant(func_type, mode)
        candidates = self.overrides_for(func_type, mode)
        if not candidates:
            return base

        # 1) 全量覆盖：直接成为默认版本（等同"提升为新基线"）
        for variant in candidates:
            if self._percent_for(variant) >= 100:
                return variant

        # 2) 灰度命中：按 user_id 稳定分桶
        if user_id is not None:
            bucket = user_bucket(user_id, salt=f"{func_type}.{mode}")
            for variant in candidates:
                if bucket < self._percent_for(variant):
                    return variant

        return base

    def version(self, func_type: str, mode: str = "cloud", user_id: Any = None) -> str:
        variant = self.resolve(func_type, mode, user_id=user_id)
        return variant.version if variant else "none"

    def get(self, func_type: str, mode: str = "cloud",
            user_id: Any = None) -> Optional[str]:
        """取模板文本，并**自动把版本写入 trace**（调用方无需记得埋点）。"""
        variant = self.resolve(func_type, mode, user_id=user_id)
        if variant is None:
            return None
        _publish_prompt_version(variant.version, variant.func_type, variant.mode)
        return variant.text

    def active_versions(self) -> Dict[str, str]:
        """列出全部 (func_type, mode) 的基础版本，便于排查"线上跑的是哪一版"。"""
        result: Dict[str, str] = {}
        for mode, templates in _BASE_SOURCES.items():
            for func_type in templates:
                variant = self.resolve(func_type, mode)
                if variant:
                    result[f"{func_type}.{mode}"] = variant.version
        return result


def _publish_prompt_version(version: str, func_type: str, mode: str) -> None:
    """把本次使用的 prompt 版本写入请求级 trace（离线调用时为空操作）。"""
    try:
        from observability import add_trace_fields
        add_trace_fields(prompt_version=version, mode=mode)
        _ = func_type  # func_type 已隐含在 version 的解析路径中，此处不额外占字段
    except Exception:  # pragma: no cover - 观测不得影响业务
        pass


# 单例。注意命名为 ``prompt_registry`` 而非 ``registry`` ——
# 后者会与子模块名 ``prompts.registry`` 撞名，导致 ``from prompts import registry``
# 取到的是实例而不是模块，是个很容易踩的坑。
prompt_registry = PromptRegistry()


def get_prompt(func_type: str, mode: str = "cloud", user_id: Any = None) -> Optional[str]:
    """模块级入口：取模板文本（等价于 ``prompt_registry.get``）。"""
    return prompt_registry.get(func_type, mode, user_id=user_id)


def prompt_version(func_type: str, mode: str = "cloud", user_id: Any = None) -> str:
    return prompt_registry.version(func_type, mode, user_id=user_id)


def reload_overrides() -> int:
    return prompt_registry.reload()
