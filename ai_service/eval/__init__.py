# -*- coding: utf-8 -*-
"""评测框架（Eval）。

为什么这是「AI 原生」最关键的一块
----------------------------------
AI 的输出是概率性的，因此**不能靠"感觉变好了"来迭代**。
没有评测集与跑分基线，就无法回答：

- 这次改 prompt / 改检索策略，到底让效果变好了还是变差了？
- 覆盖率、幻觉率、拒答率、延迟、成本分别是什么水平？
- 发布前的质量门禁是什么？

本目录提供一套**可离线自检、可用于 CI 门禁**的评测体系：

::

    eval/
    ├─ datasets/           黄金样本（JSONL，按能力分文件）
    ├─ schema.py           样本与结果的数据结构
    ├─ metrics.py          指标计算（要点覆盖 / 禁止项 / 延迟 / token）
    ├─ providers.py        回答来源：echo(基线) / reference(校准) / http(真实链路)
    └─ runner.py           CLI 跑分 + Markdown 报告 + 前后对比

两种运行模式的意义
------------------
- ``--provider reference``：用参考回答跑分。**正确的指标实现应当在此模式下
  接近 100% 通过**。它是"尺子本身的校准"，保证 before/after 的差异有意义。
- ``--provider echo``：什么都不做的对照基线，提供一个地面分数。

快速使用
--------
::

    python -m eval.runner --provider reference --out eval/results/ceiling.json
    python -m eval.runner --provider echo      --out eval/results/baseline.json
    python -m eval.runner --provider http      --out eval/results/after.json
    python -m eval.runner --compare eval/results/baseline.json eval/results/after.json

退出码：0 = 通过；1 = 存在禁止项违规；2 = 存在相对 before 的回归或安全违规。
可直接作为 CI 门禁使用。
"""

from eval.metrics import evaluate_case, summarize
from eval.schema import CaseResult, EvalCase, load_dataset, load_datasets

__all__ = [
    "EvalCase",
    "CaseResult",
    "load_dataset",
    "load_datasets",
    "evaluate_case",
    "summarize",
]
