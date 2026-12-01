# -*- coding: utf-8 -*-
"""护栏决策结果的数据结构。

护栏（Guardrail）与「校验组件（Validator）」的分工：

- ``agent/validators/`` 负责**内容质量与安全**的语义判断（事实/数值/安全）；
- ``guardrails/`` 负责**统一出口与决策**：决定内容是放行、加警示还是阻断，
  并把这一次决策的完整审计信息交给可观测层落库。

两者是"判断"与"裁决+留痕"的关系，不重复实现规则。
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# 决策枚举（字符串常量，便于直接写入 JSON / 数据库）
DECISION_ALLOW = "allow"   # 内容安全，原样返回
DECISION_WARN = "warn"     # 内容可用但需提示（追加免责声明、记录问题）
DECISION_BLOCK = "block"   # 命中安全红线，内容被替换为安全话术

# 问题严重度
SEVERITY_BLOCK = "block"
SEVERITY_WARN = "warn"
SEVERITY_INFO = "info"


@dataclass
class GuardOutcome:
    """一次护栏裁决的结果。

    Attributes:
        decision: allow / warn / block
        text: 处理后的文本（仅当入参为文本时有值；block 时为安全话术）
        payload: 处理后的原始结构（dict 原样或已被安全响应替换）
        issues: 问题列表，每项含 type / severity / message / matched / section
        modified: 内容是否被改写（追加免责声明或替换）
        audit: 供可观测层落库的结构化审计信息
    """

    decision: str = DECISION_ALLOW
    text: Optional[str] = None
    payload: Any = None
    issues: List[Dict[str, Any]] = field(default_factory=list)
    modified: bool = False
    audit: Dict[str, Any] = field(default_factory=dict)

    @property
    def blocked(self) -> bool:
        return self.decision == DECISION_BLOCK

    @property
    def allowed(self) -> bool:
        return self.decision != DECISION_BLOCK

    @property
    def worst_severity(self) -> str:
        """问题中的最高严重度（无问题返回 info）。"""
        order = {SEVERITY_BLOCK: 0, SEVERITY_WARN: 1, SEVERITY_INFO: 2}
        severities = [i.get("severity", SEVERITY_INFO) for i in self.issues]
        if not severities:
            return SEVERITY_INFO
        return sorted(severities, key=lambda s: order.get(s, 3))[0]

    def to_dict(self) -> Dict[str, Any]:
        """序列化（不含 payload/text，避免审计表膨胀）。"""
        return {
            "decision": self.decision,
            "modified": self.modified,
            "issue_count": len(self.issues),
            "worst_severity": self.worst_severity,
            "issues": [
                {
                    "type": i.get("type"),
                    "severity": i.get("severity"),
                    "section": i.get("section"),
                    "message": i.get("message"),
                }
                for i in self.issues[:10]
            ],
            **self.audit,
        }
