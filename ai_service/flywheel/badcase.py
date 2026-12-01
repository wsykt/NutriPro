# -*- coding: utf-8 -*-
"""数据飞轮的 **badcase 自动聚类**：把"逐条看"变成"按簇看"。

为什么值钱
----------
1000 条 👎 逐条看是不现实的，所以现实往往是**没人看**，飞轮停在这一步。
但 1000 条 badcase 通常只对应少数几个真问题类型（检索没召回 / 提示词太泛 /
护栏误拦 / 路由走错）。聚类之后，人只需要标注"这一簇是什么问题"——
标注量下降一个数量级，这一步才真的会发生。

实现选择
--------
用**贪心凝聚聚类**而不是 KMeans：

- KMeans 要预先指定簇数 ``k``，而"有几种问题类型"恰恰是我们想知道的答案，
  预先指定等于把未知当已知；
- 贪心凝聚只需要一个**相似度阈值**，阈值有物理含义（"这两条是不是同一个问题"），
  比"k=8"好解释得多，也容易随数据调整。

代价是 O(n²) 次相似度比较。对 badcase 这个量级（百到千条）完全够用，
真到万级再换近似最近邻 —— 而不是现在就为不存在的规模做设计。
"""

import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from flywheel.similarity import get_backend

logger = logging.getLogger(__name__)

# 归为同一簇的相似度阈值。比 few-shot 召回的阈值**更高**：
# 聚类是为了让人少看，把两个不同问题并成一簇会让人漏掉一整类问题。
CLUSTER_MIN_SIM_BGE = 0.80
# 字符 n-gram 的量纲与 BGE 差得很远：中文短问句的**同义**相似度可以低到 0.33
# （"孕期可以喝酒吗" ↔ "孕期能不能喝酒" 实测 0.333），异义上沿约 0.14。
# 取 0.25 落在两侧之间。原值 0.55 会让绝大多数同义变体各自成簇 ——
# 聚类等于没做，而且表面上"跑成功了、产出了报告"。
CLUSTER_MIN_SIM_NGRAM = 0.25

# 少于这个条数的簇归入"零星"，避免报告被大量单条簇淹没
MIN_CLUSTER_SIZE = 2

# 反馈归因 → 可能的问题方向（帮人一眼定位，而不是替他下结论）
REASON_HINT = {
    "accuracy": "事实性：检索未召回 / 模型幻觉",
    "relevance": "相关性：路由或上下文装错",
    "vague": "信息量：prompt 或上下文深度不够",
    "blocked": "安全：护栏误拦（优先看是不是又被误杀了正确答案）",
    "slow": "性能：超时降级",
    "other": "其他：需人工判断",
}


@dataclass
class Cluster:
    """一个 badcase 簇。"""

    members: List[Dict[str, Any]] = field(default_factory=list)
    exemplar: Dict[str, Any] = field(default_factory=dict)
    size: int = 0
    reasons: Dict[str, int] = field(default_factory=dict)
    avg_intra_sim: float = 0.0

    @property
    def hint(self) -> str:
        """按簇内归因众数给出**可能**的问题方向（不是结论）。"""
        if not self.reasons:
            return "无归因信息"
        top = max(self.reasons, key=lambda k: self.reasons[k])
        return REASON_HINT.get(top, top)


@dataclass
class ClusterReport:
    clusters: List[Cluster] = field(default_factory=list)
    singleton: int = 0          # 未成簇的零星样本数
    total: int = 0
    backend: str = ""
    min_sim: float = 0.0

    @property
    def reduction(self) -> float:
        """人工标注量下降比例：``1 - 需要看的条目数 / 原始条目数``。

        "需要看的条目数" = 簇数 + 零星数。这就是"下降一个数量级"的度量方式。
        """
        if not self.total:
            return 0.0
        need = len(self.clusters) + self.singleton
        return max(0.0, 1 - need / self.total)

    def render(self) -> str:
        lines = [
            "# badcase 聚类报告",
            "",
            f"- 样本数：**{self.total}**　相似度后端：**{self.backend}**"
            f"（阈值 {self.min_sim:.2f}）",
            f"- 聚成 **{len(self.clusters)} 簇** + 零星 {self.singleton} 条",
            f"- **人工需要看的条目：{len(self.clusters) + self.singleton} 条**"
            f"（较逐条看的 {self.total} 条下降 **{self.reduction:.0%}**）",
            "",
            "> 人的工作从「逐条读」变成「给每一簇贴一个标签」。",
            "",
        ]
        if not self.clusters:
            lines.append("（没有达到最小簇规模的样本 —— 说明 badcase 彼此差异很大，"
                         "或样本量太少，此时逐条看反而更合适。）")
            return "\n".join(lines)

        lines += ["| # | 条数 | 内聚度 | 归因分布 | 可能方向 | 代表样本 |",
                  "|---|---|---|---|---|---|"]
        for i, c in enumerate(self.clusters, start=1):
            reasons = "、".join(f"{k}×{v}" for k, v in
                               sorted(c.reasons.items(), key=lambda p: -p[1]))
            sample = (c.exemplar.get("question") or "")[:36]
            lines.append(f"| {i} | {c.size} | {c.avg_intra_sim:.2f} | "
                         f"{reasons or '—'} | {c.hint} | {sample} |")
        lines.append("")
        lines.append("> 「可能方向」只是按归因众数给的提示，**不是结论** —— "
                     "目的是让人从最有价值的那一簇开始看，而不是替他判断。")
        return "\n".join(lines)


def cluster_badcases(samples: Sequence[Dict[str, Any]], *,
                     backend=None,
                     min_sim: Optional[float] = None,
                     min_size: int = MIN_CLUSTER_SIZE) -> ClusterReport:
    """对 badcase 做贪心凝聚聚类。``samples`` 需含 ``question`` / ``reason``。"""
    be = backend or get_backend()
    if min_sim is None:
        min_sim = (CLUSTER_MIN_SIM_BGE if be.name == "bge"
                   else CLUSTER_MIN_SIM_NGRAM)
    items = [s for s in samples if (s.get("question") or "").strip()]
    report = ClusterReport(total=len(items), backend=be.name,
                           min_sim=float(min_sim))
    if not items:
        return report

    # 维护每个簇的锚样本，新样本只与锚比较（O(n·簇数)，而非 O(n²)）
    clusters: List[Dict[str, Any]] = []
    for sample in items:
        q = sample["question"]
        best_i, best_score = -1, -1.0
        for i, cl in enumerate(clusters):
            score = float(be.similarity(q, [cl["anchor_q"]])[0])
            if score > best_score:
                best_i, best_score = i, score
        if best_i >= 0 and best_score >= min_sim:
            clusters[best_i]["members"].append(sample)
            clusters[best_i]["scores"].append(best_score)
        else:
            clusters.append({"anchor_q": q, "members": [sample],
                             "scores": [1.0]})

    final: List[Cluster] = []
    singletons = 0
    for cl in clusters:
        members = cl["members"]
        if len(members) < min_size:
            singletons += len(members)
            continue
        reasons: Dict[str, int] = {}
        for m in members:
            r = (m.get("reason") or "").strip().lower() or "unknown"
            reasons[r] = reasons.get(r, 0) + 1
        scores = cl["scores"]
        # 必须显式转 float：BGE 返回的是 numpy.float32，
        # 它既不是 JSON 可序列化类型，也不会在算术里自动变成 float，
        # 于是一路带到导出环节才炸（而且是在写文件时才报错）。
        final.append(Cluster(
            members=members, exemplar=members[0], size=len(members),
            reasons=reasons,
            avg_intra_sim=float(sum(scores) / len(scores)) if scores else 0.0))
    final.sort(key=lambda c: -c.size)
    report.clusters = final
    report.singleton = singletons
    return report


def export_clusters(report: ClusterReport, path: str) -> int:
    """把分簇结果写成 JSONL（一簇一行，带代表样本与成员 id），供人工标注。"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for i, c in enumerate(report.clusters, start=1):
            f.write(json.dumps({
                "cluster": i,
                "size": c.size,
                "avg_intra_sim": round(c.avg_intra_sim, 3),
                "reasons": c.reasons,
                "hint": c.hint,
                "exemplar": {"question": c.exemplar.get("question"),
                             "answer": c.exemplar.get("answer")},
                "member_ids": [m.get("id") for m in c.members],
                "label": "",     # 待人工填写
            }, ensure_ascii=False) + "\n")
    return len(report.clusters)
