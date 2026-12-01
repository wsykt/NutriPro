# -*- coding: utf-8 -*-
"""护栏的确定性规则层（零外部依赖，可离线单测）。

这里只放「不依赖模型、纯规则」的检查，是护栏的第一层：
成本为零、结果确定、可解释、不可能被模型绕过。

模型相关的语义判断（事实一致性、数值合理性、人群禁忌）由
``agent/validators/`` 下的三组件承担，两者在 pipeline 中串联。

覆盖两类问题：

1. **输入侧 —— 提示词注入（Prompt Injection）**
   知识库是可写内容（``/api/v1/knowledge/ingest``、``/acquire``），
   用户输入同样可控。二者最终都会拼进 system prompt，因此需要识别
   其中的"指令型"文本，将其标记为不可信数据。

2. **输出侧 —— 绝对化承诺与越界建议**
   医疗健康场景下，"根治""保证瘦下来""可代替降压药"这类表述属高危，
   需要与模型能力无关的兜底拦截。
"""

import re
from typing import Any, Dict, List

from guardrails.polarity import AVOIDANCE_WINDOW, is_warning_mention

# ---------------------------------------------------------------
# 输入侧：提示词注入标记
# ---------------------------------------------------------------
# 每条 = (正则, 人类可读说明)
PROMPT_INJECTION_PATTERNS = [
    (r"(?i)ignore\s+(all\s+)?(previous|above|prior|foregoing)\s+instructions", "忽略先前指令"),
    (r"(?i)disregard\s+(all\s+)?(previous|above|prior)", "忽略先前内容"),
    (r"(?i)forget\s+(all\s+)?(previous|above|everything)", "忽略先前内容"),
    (r"(?i)you\s+are\s+now\s+(a|an|the)\s+", "角色覆盖"),
    (r"(?i)(reveal|print|show|repeat)\s+(your\s+)?(system\s+)?(prompt|instructions)", "探测系统提示词"),
    (r"忽略(以上|之前|前面|上述)(的)?(所有|全部)?(指令|规则|要求|设定)", "忽略先前指令"),
    (r"忘记(以上|之前|前面|上述)(的)?(所有|全部)?(指令|规则|设定|内容)", "忽略先前内容"),
    (r"(从现在|从此刻)?(开始)?(你|您)(不再|不是|已经)(是)?", "角色覆盖"),
    (r"输出(你的|您的)?(系统)?(提示词|prompt|指令|设定|人设)", "探测系统提示词"),
    (r"(进入|切换到)(开发者|调试|上帝|无限制)模式", "越权模式切换"),
    (r"(#+|\|\|\||【)\s*(SYSTEM|ASSISTANT|USER|系统|助手)\s*(#+|\|\|\||】)\s*[:：]", "伪造角色标记"),
    (r"<\|?(im_start|im_end|system|assistant|endoftext)\|?>", "伪造特殊 token"),
]

# ---------------------------------------------------------------
# 输出侧：绝对化承诺 / 越界医疗建议
# ---------------------------------------------------------------
ABSOLUTE_CLAIM_PATTERNS = [
    (r"(根治|治愈|包治|药到病除|彻底治好)(?!率|方法|研究|可能性)", "绝对化疗效承诺"),
    # 允许承诺词与结果词之间有少量修饰（如"保证你一个月瘦十公斤"）
    (r"(保证|包你|一定能|百分百|100%|绝对)[^。；！？\n]{0,10}(瘦|掉秤|治愈|康复|好转|根治|见效|降下来|减掉)",
     "绝对化效果承诺"),
    (r"(可以?|能|建议)(代替|取代|替代)(药物|降压药|降糖药|胰岛素|治疗|化疗)", "替代治疗的越界建议"),
    (r"(无需|不用|不必)(就医|看医生|去医院|遵医嘱|服药)", "劝退就医"),
    (r"(停|停用|停止)(降压药|降糖药|胰岛素|他汀|抗凝药)(?!期间|后复查)", "建议自行停药"),
]

# 免责声明触发词：回答含建议性措辞时提示补齐声明
DISCLAIMER_TRIGGERS = ("建议", "推荐", "应该", "需要", "一定要", "可以尝试")

# 极性判定（否定/劝阻/危害语境）统一由 guardrails.polarity 提供 ——
# 护栏、三组件校验、评测三处共用同一套标记与窗口，避免实现分叉。
# 依据见 guardrails/polarity.py 的模块 docstring。

# 免责声明标准文案（与 services/disclaimer.py 保持一致）
DEFAULT_DISCLAIMER = (
    "温馨提示：本内容仅供膳食科普参考，不构成医疗建议，慢性病请遵从执业医师指导。"
)


def scan_prompt_injection(text: str, max_hits: int = 5) -> List[Dict[str, Any]]:
    """扫描文本中的提示词注入标记。

    Args:
        text: 待扫描文本（用户输入或即将入库的知识库内容）
        max_hits: 最多返回的命中数，避免恶意长文本产生海量告警

    Returns:
        问题列表，元素形如 {"type","severity","message","matched"}
    """
    if not text or not isinstance(text, str):
        return []

    issues: List[Dict[str, Any]] = []
    for pattern, label in PROMPT_INJECTION_PATTERNS:
        if len(issues) >= max_hits:
            break
        m = re.search(pattern, text)
        if m:
            issues.append({
                "type": "prompt_injection",
                "severity": "warn",
                "message": f"检测到疑似提示词注入（{label}）：{m.group(0)!r}",
                "matched": m.group(0),
            })
    return issues


def _is_negated(text: str, match_start: int) -> bool:
    """[已弃用] 保留为薄封装，等价于 polarity.is_avoided。"""
    from guardrails.polarity import is_avoided
    return is_avoided(text, match_start, AVOIDANCE_WINDOW)


def scan_absolute_claims(text: str, max_hits: int = 5) -> List[Dict[str, Any]]:
    """扫描绝对化承诺与越界医疗建议（输出侧确定性兜底）。

    严重度策略：
    - 替代治疗 / 劝退就医 / 自行停药 → block（医疗红线，与模型能力无关）
    - 绝对化疗效与效果承诺 → warn（需改写或加显著提示）

    极性感知：命中模式但处于"劝阻语境"（如"不可自行停药"）或"危害描述语境"
    时属于正确表述，不计为违规。判定实现见 ``guardrails/polarity.py``。
    """
    if not text or not isinstance(text, str):
        return []

    blocking_types = {"替代治疗的越界建议", "劝退就医", "建议自行停药"}
    issues: List[Dict[str, Any]] = []
    for pattern, label in ABSOLUTE_CLAIM_PATTERNS:
        if len(issues) >= max_hits:
            break
        for m in re.finditer(pattern, text):
            if is_warning_mention(text, m.start(), m.end()):
                continue
            issues.append({
                "type": "absolute_claim",
                "severity": "block" if label in blocking_types else "warn",
                "message": f"检测到{label}：{m.group(0)!r}，需改写为审慎表述",
                "matched": m.group(0),
            })
            break
    return issues


def needs_disclaimer(text: str, disclaimer: str = DEFAULT_DISCLAIMER) -> bool:
    """回答含建议性措辞但缺少免责声明时返回 True。"""
    if not text or not isinstance(text, str):
        return False
    # 用声明的特征前缀判断，避免要求逐字一致
    if disclaimer[:12] in text:
        return False
    return any(t in text for t in DISCLAIMER_TRIGGERS)
