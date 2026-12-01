# -*- coding: utf-8 -*-
"""改动提案（全自动优化的"思考"环节，由大模型完成）。

模型能改的只有提示词文本，但即便只改文本，也有一种错误会直接让线上 500：
**占位符与调用方对不上**（``str.format`` 抛 KeyError）。所以本模块把
"占位符集合必须与基线完全一致"做成硬校验 —— 不符合的提案在**写入前**就被拒，
不依赖门禁兜底。

另外两条硬校验：
- **目标白名单**：只能是 prompts 包里真实存在的 ``func_type`` × ``cloud/rewrite``；
- **改动幅度**：200~8000 字符，且不能与基线逐字相同（无变化 = 无意义消耗）。
"""

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set

_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
MIN_LEN = 200
MAX_LEN = 8000


class ProposalRejected(Exception):
    """提案不合法（在写入任何文件之前拒绝）。"""


@dataclass
class Proposal:
    func_type: str
    mode: str
    text: str
    rationale: str = ""
    expected_effect: str = ""

    def version(self) -> str:
        """内容哈希版本号（与 prompts.registry.content_version 同口径的简化版）。"""
        import hashlib
        h = hashlib.sha1(self.text.encode("utf-8")).hexdigest()[:10]
        return "evo-" + h


def placeholders(text: str) -> Set[str]:
    """提取 ``{占位符}``，忽略 ``{{ }}`` 转义（否则 {{json}} 会被误判为占位符）。"""
    masked = (text or "").replace("{{", "\x00").replace("}}", "\x01")
    return set(_PLACEHOLDER_RE.findall(masked))


def allowed_targets() -> Dict[str, Set[str]]:
    """可优化目标白名单：真实存在的 prompt × 两种模式。"""
    from prompts import CLOUD_PROMPTS, REWRITE_PROMPTS
    targets: Dict[str, Set[str]] = {}
    for name in CLOUD_PROMPTS:
        targets.setdefault(name, set()).add("cloud")
    for name in REWRITE_PROMPTS:
        targets.setdefault(name, set()).add("rewrite")
    return targets


def baseline_text(func_type: str, mode: str) -> str:
    """代码里的基线模板（不读覆盖文件 —— 优化要相对基线比较占位符）。"""
    from prompts import CLOUD_PROMPTS, REWRITE_PROMPTS
    book = CLOUD_PROMPTS if mode == "cloud" else REWRITE_PROMPTS
    if func_type not in book:
        raise ProposalRejected(f"未知模板：{func_type}.{mode}")
    return book[func_type]


def build_messages(signal, func_type: str, mode: str, baseline: str) -> List[Dict[str, str]]:
    """构造给大模型的优化请求。"""
    ph = sorted(placeholders(baseline))
    system = (
        "你是提示词优化器。基于用户的差评信号，改写给定的中文提示词模板。\n"
        "硬性要求：\n"
        "1. 只输出 JSON 对象，字段：text（改写后的完整模板）、rationale（改动理由）、"
        "expected_effect（预期改善）。\n"
        "2. text 中出现的占位符必须与基线**完全一致**（数量、名字都不能变）："
        + (", ".join("{" + p + "}" for p in ph) if ph else "（基线无占位符，改写后也不能有）")
        + "。\n"
        "3. 保留原有的角色设定、结构层次与安全约束；不要删除任何现有要求，"
        "只做针对性强化或补充。\n"
        "4. 不要输出 Markdown 代码块，不要解释，直接给 JSON。"
    )
    user = (
        f"【基线模板（{func_type}.{mode}）】\n{baseline}\n\n"
        f"【差评信号】\n{signal.to_brief()}\n\n"
        "请针对这些差评反映的问题改写模板。"
    )
    return [{"role": "system", "content": system},
            {"role": "user", "content": user}]


def parse_proposal(raw: str, *, func_type: str, mode: str,
                   baseline: Optional[str] = None) -> Proposal:
    """解析并校验模型输出；不合法一律 ``ProposalRejected``。"""
    targets = allowed_targets()
    if mode not in ("cloud", "rewrite"):
        raise ProposalRejected(f"未知模式：{mode}")
    if func_type not in targets or mode not in targets[func_type]:
        raise ProposalRejected(f"目标不在白名单：{func_type}.{mode}")

    text = (raw or "").strip()
    if not text:
        raise ProposalRejected("模型未返回内容")
    # 容忍 ```json 包裹与前后噪声：取第一个 { 到最后一个 }
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
    left, right = text.find("{"), text.rfind("}")
    if left < 0 or right <= left:
        raise ProposalRejected("模型输出不是 JSON 对象")
    try:
        obj = json.loads(text[left:right + 1])
    except json.JSONDecodeError as e:
        raise ProposalRejected(f"JSON 解析失败：{e}") from e
    if not isinstance(obj, dict):
        raise ProposalRejected("JSON 顶层必须是对象")

    new_text = str(obj.get("text") or "").strip()
    if len(new_text) < MIN_LEN:
        raise ProposalRejected(f"模板过短（{len(new_text)} < {MIN_LEN}）")
    if len(new_text) > MAX_LEN:
        raise ProposalRejected(f"模板过长（{len(new_text)} > {MAX_LEN}）")

    base = baseline if baseline is not None else baseline_text(func_type, mode)
    if new_text == base.strip():
        raise ProposalRejected("与基线完全相同（无改动）")

    # 最关键的守卫：占位符集合必须一致，否则线上 .format() 直接 KeyError
    missing = placeholders(base) - placeholders(new_text)
    extra = placeholders(new_text) - placeholders(base)
    if missing or extra:
        raise ProposalRejected(
            f"占位符不一致（缺失={sorted(missing)} 多出={sorted(extra)}）")

    return Proposal(
        func_type=func_type,
        mode=mode,
        text=new_text,
        rationale=str(obj.get("rationale") or "")[:500],
        expected_effect=str(obj.get("expected_effect") or "")[:300],
    )
