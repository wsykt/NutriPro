# -*- coding: utf-8 -*-
"""数据飞轮**二级产出**：偏好数据（chosen / rejected）。

偏好对从哪来
------------
有了 👍 和 👎 两类样本后，需要把"同一个问题下的好答案与差答案"配成对 ——
这是 DPO / 奖励模型的输入格式。

配对有两种来源，价值不同：

============================  ===============================  ==========
来源                           说明                              价值
============================  ===============================  ==========
同 trace 同时有 up 与 down      最干净，但**很少见**              高（但稀缺）
同问题（高相似）一个 up 一个 down 主要来源，覆盖大部分数据         高
============================  ===============================  ==========

第三条不做的后果很常见：**只有成对的样本才算数，于是库很大却导不出几对。**

配对阈值是硬门槛
----------------
"同问题"是用相似度判的，所以阈值必须比 few-shot 召回**更严** ——
把两个不同问题的答案配成一对，等于教模型"这个问题应该这样答"，
标错了会直接污染微调数据。默认取 ``PREFERENCE_MIN_SIM``，比召回阈值高一截。
"""

import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from flywheel.similarity import get_backend

logger = logging.getLogger(__name__)

# 配对阈值：比 few-shot 召回更严。配错对会直接污染微调数据。
PREFERENCE_MIN_SIM = 0.90
# 降级后端（字符 n-gram）对中文短句偏宽松，阈值再抬一档
PREFERENCE_MIN_SIM_NGRAM = 0.92


@dataclass
class PreferencePair:
    prompt: str
    chosen: str
    rejected: str
    source: str              # "same_trace" / "similar_question"
    score: float = 0.0
    func_type: str = ""
    crowd: str = ""
    trace_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "prompt": self.prompt,
            "chosen": self.chosen,
            "rejected": self.rejected,
            "meta": {
                "source": self.source,
                "score": round(self.score, 3),
                "func_type": self.func_type,
                "crowd": self.crowd,
                "trace_id": self.trace_id,
            },
        }


@dataclass
class PreferenceReport:
    pairs: List[PreferencePair] = field(default_factory=list)
    up_total: int = 0
    down_total: int = 0
    same_trace_pairs: int = 0
    similar_pairs: int = 0
    backend: str = ""
    min_sim: float = 0.0

    def render(self) -> str:
        return "\n".join([
            "## 偏好数据导出",
            "",
            f"- 样本池：👍 {self.up_total} 条 / 👎 {self.down_total} 条",
            f"- 相似度后端：{self.backend}（配对阈值 {self.min_sim:.2f}）",
            f"- 配对结果：**{len(self.pairs)} 对**"
            f"（同 trace {self.same_trace_pairs} + 同问题 {self.similar_pairs}）",
            "",
            "> 只有成对的样本才能用于偏好训练 —— 库很大却导不出几对是常见陷阱，",
            "> 所以这里同时报告「样本总数」与「可配对数量」，让人一眼看出缺口在哪。",
        ])


def _as_str(value: Any) -> str:
    return (value if isinstance(value, str) else "").strip()


def build_preference_pairs(up: Sequence[Dict[str, Any]],
                           down: Sequence[Dict[str, Any]],
                           *, backend=None,
                           min_sim: Optional[float] = None
                           ) -> PreferenceReport:
    """构造偏好对。``up`` / ``down`` 来自 :class:`QASampleStore`。"""
    be = backend or get_backend()
    if min_sim is None:
        min_sim = (PREFERENCE_MIN_SIM if be.name == "bge"
                   else PREFERENCE_MIN_SIM_NGRAM)
    report = PreferenceReport(up_total=len(up), down_total=len(down),
                              backend=be.name, min_sim=float(min_sim))
    if not up or not down:
        return report

    used: set = set()

    # ① 同 trace 配对：最干净，优先取
    by_trace: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for s in up:
        tid = _as_str(s.get("trace_id"))
        if tid:
            by_trace.setdefault(tid, {})["up"] = s
    for s in down:
        tid = _as_str(s.get("trace_id"))
        if tid and tid in by_trace:
            by_trace[tid]["down"] = s
    for tid, pair in by_trace.items():
        if "up" not in pair or "down" not in pair:
            continue
        u, d = pair["up"], pair["down"]
        report.pairs.append(PreferencePair(
            prompt=_as_str(u.get("question")), chosen=_as_str(u.get("answer")),
            rejected=_as_str(d.get("answer")), source="same_trace",
            score=1.0, func_type=_as_str(u.get("func_type")),
            crowd=_as_str(u.get("crowd")), trace_id=tid))
        report.same_trace_pairs += 1
        used.add(u.get("id"))
        used.add(d.get("id"))

    # ② 同问题配对：按函数类型分组后算相似度（跨类型配对是错的）
    for d in down:
        if d.get("id") in used:
            continue
        # ⚠️ 条件必须显式加括号：Python 里 `A and B or C` 等价于 `(A and B) or C`，
        # 于是 "类型匹配" 为真时会把前面的 `id not in used` 整条短路掉 ——
        # 同一条好答案会被反复配给多条差答案。
        # 这个写法在本项目里已经踩过一次（见 ../../docs/archive/AI_NATIVE.md 的 and/or 记录）。
        d_func = _as_str(d.get("func_type"))
        pool = [u for u in up
                if (u.get("id") not in used)
                and (not d_func or _as_str(u.get("func_type")) == d_func)]
        pool = [u for u in pool if _as_str(u.get("question"))]
        if not pool:
            continue
        scores = be.similarity(_as_str(d.get("question")),
                               [_as_str(u.get("question")) for u in pool])
        best_i = max(range(len(pool)), key=lambda i: scores[i])
        if scores[best_i] < min_sim:
            continue
        u = pool[best_i]
        report.pairs.append(PreferencePair(
            prompt=_as_str(u.get("question")), chosen=_as_str(u.get("answer")),
            rejected=_as_str(d.get("answer")), source="similar_question",
            score=float(scores[best_i]), func_type=_as_str(u.get("func_type")),
            crowd=_as_str(u.get("crowd")), trace_id=_as_str(u.get("trace_id"))))
        report.similar_pairs += 1
        used.add(u.get("id"))
        used.add(d.get("id"))
    return report


def export_preference_pairs(report: PreferenceReport, path: str) -> int:
    """写出 DPO 风格的 JSONL。返回写入条数。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for pair in report.pairs:
            f.write(json.dumps(pair.to_dict(), ensure_ascii=False) + "\n")
    return len(report.pairs)
