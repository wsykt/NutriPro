# -*- coding: utf-8 -*-
"""个人信息（PII）脱敏。

为什么这是上线前置条件而不是优化项
----------------------------------
``traces`` 表存的是**用户健康问答**：里面天然会含姓名、年龄、慢病史，
再叠加手机号/身份证/住址就构成敏感个人信息。上线前必须具备两条能力：

1. **默认不落原文**（``TRACE_STORE_CONTENT=false``）—— 只落结构化字段
   （route / prompt_version / 检索条数 / 护栏裁决），这已能完成绝大多数归因；
2. **需要落原文时先脱敏** —— 本模块提供 ``redact()``。

设计取舍：宁可漏脱，不可错脱
----------------------------
脱敏有两侧风险：

- **漏脱**：敏感信息进入日志 → 合规风险；
- **错脱**：把正常内容替换掉 → 日志失去诊断价值。

本模块对**结构化强标识**（手机号、身份证、邮箱、银行卡）采用宽松策略 ——
格式特征明确，误伤概率极低；对**姓名**采用**保守策略** ——
中文姓名没有可靠边界，只在与称谓/引导词共现时才替换
（"我叫张伟""姓名：李小明""张女士"），绝不裸匹配两三字中文串。
因为"把『高血压』误认成姓名"这类错脱会直接毁掉排查能力，代价高于少量漏脱。
"""

import logging
import re
from typing import Dict, Tuple

logger = logging.getLogger(__name__)

# 替换占位符：保留"这里有个什么类型的信息"，而不是抹成空白 ——
# 空字符串会让上下文断裂（"我的手机号是。"读起来像模型答错了）。
_MASKS = {
    "phone": "[手机号]",
    "id_card": "[身份证]",
    "bank_card": "[银行卡]",
    "email": "[邮箱]",
    "landline": "[电话]",
    "name": "[姓名]",
    "address": "[地址]",
}

# 结构化强标识：格式特征明确，可用边界断言避免误伤相邻数字
# 使用 (?<!\d) / (?!\d) 而非 \b —— 中文文本中 \b 的行为不可靠。
_STRUCTURED_PATTERNS = (
    # 身份证：18 位（末位可为 X）。必须排在银行卡之前，否则被后者先吃掉
    ("id_card", re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")),
    # 手机号：1 开头 11 位
    ("phone", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    # 银行卡：16~19 位连续数字
    ("bank_card", re.compile(r"(?<!\d)\d{16,19}(?!\d)")),
    # 邮箱
    ("email", re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")),
    # 固话：（010）12345678 / 010-1234567
    ("landline", re.compile(r"(?:\(?0\d{2,3}\)?[-\s]?)\d{7,8}(?!\d)")),
)

# 姓名：只在**有明确证据**时才替换（保守策略，详见模块 docstring）
_NAME_PATTERNS = (
    # 引导词 + 姓名："我叫张伟" "姓名：李小明" "患者：王芳"
    re.compile(r"(?P<lead>我叫|姓名\s*[:：]\s*|患者\s*[:：]\s*|用户\s*[:：]\s*)(?P<name>[\u4e00-\u9fa5]{2,4})"),
    # 姓氏 + 称谓："张女士" "李大爷"（仅限常见称谓，避免误伤普通名词）
    re.compile(r"(?P<name>[\u4e00-\u9fa5])(?P<lead>先生|女士|阿姨|叔叔|大爷|大妈|老太太)"),
)

# 住址：只在有明确引导词时替换（"住址：xx"），不做裸匹配
_ADDRESS_PATTERN = re.compile(
    r"(?P<lead>住址\s*[:：]\s*|地址\s*[:：]\s*|住在)(?P<addr>[^\n，。；,;]{4,40})"
)


def enabled() -> bool:
    """脱敏总开关（配置读取失败时默认开启 —— 缺省应偏安全）。"""
    try:
        from config.settings import settings
        return bool(getattr(settings, "PII_REDACTION_ENABLED", True))
    except Exception:  # pragma: no cover
        return True


def redact(text: str) -> Tuple[str, Dict[str, int]]:
    """脱敏文本，返回 ``(脱敏后文本, 各类命中次数)``。

    命中次数用于审计："这次记录脱掉了 2 个手机号"本身是需要留痕的事实。

    非字符串输入原样返回（调用方可能是 dict/list，交由上层处理）。
    """
    if not text or not isinstance(text, str):
        return text, {}
    if not enabled():
        return text, {}

    hits: Dict[str, int] = {}
    result = text

    for label, pattern in _STRUCTURED_PATTERNS:
        result, count = pattern.subn(_MASKS[label], result)
        if count:
            hits[label] = hits.get(label, 0) + count

    # 姓名：把引导词保留、只替换姓名部分（保留可读性）
    for pattern in _NAME_PATTERNS:
        def _name_repl(match: "re.Match") -> str:
            groups = match.groupdict()
            if "lead" in groups and groups.get("lead"):
                return f"{groups['lead']}{_MASKS['name']}"
            return f"{groups.get('name', '')}{_MASKS['name']}"
        result, count = pattern.subn(_name_repl, result)
        if count:
            hits["name"] = hits.get("name", 0) + count

    def _addr_repl(match: "re.Match") -> str:
        return f"{match.group('lead')}{_MASKS['address']}"

    result, count = _ADDRESS_PATTERN.subn(_addr_repl, result)
    if count:
        hits["address"] = hits.get("address", 0) + count

    return result, hits


def redact_with_audit(text: str) -> Tuple[str, Dict[str, int]]:
    """``redact`` 的带日志版本：脱敏并记录审计日志（不记录原文）。"""
    redacted, hits = redact(text)
    if hits:
        logger.info("[pii] 已脱敏 %s", ", ".join(f"{k}×{v}" for k, v in sorted(hits.items())))
    return redacted, hits


def should_store_content() -> bool:
    """是否允许把问答正文写入 trace（默认不允许）。

    默认 ``False``：只落结构化字段即可完成绝大多数归因，
    而正文属于敏感个人信息 —— 不必为了"偶尔复盘"而承担长期存储风险。
    需要临时开启时设置 ``TRACE_STORE_CONTENT=true``，并确保访问有审计。
    """
    try:
        from config.settings import settings
        return bool(getattr(settings, "TRACE_STORE_CONTENT", False))
    except Exception:  # pragma: no cover
        return False


def safe_for_storage(text: str) -> Tuple[str, Dict[str, int]]:
    """写入持久化前统一调用：按配置决定是否保留正文，保留时先脱敏。"""
    if not should_store_content():
        # 不保留正文：只回传长度与命中信息，供统计而不泄内容
        redacted, hits = redact(text)
        return "", hits
    return redact_with_audit(text)
