# -*- coding: utf-8 -*-
"""数据飞轮（Data Flywheel）：把历史使用记录变成系统变好的燃料。

三级产出，成本递增、见效递减 —— 所以**从一级开始**：

========  ==========================================  ==========  ========
级别       产出                                        见效        成本
========  ==========================================  ==========  ========
一级       few-shot 样本库（相似问题注入历史优质回答）   立刻        极低
二级       偏好数据（chosen / rejected 对）             需积累      低
三级       DPO / SFT 微调本地小模型                     需千级样本   高
========  ==========================================  ==========  ========

模块
----
- :mod:`flywheel.similarity` —— 相似度后端（BGE 优先，可确定性降级）
- :mod:`flywheel.store`      —— 样本库（自带脱敏、护栏入池检查、留存）
- :mod:`flywheel.fewshot`    —— 一级：召回与注入
- :mod:`flywheel.preference` —— 二级：偏好对导出
- :mod:`flywheel.badcase`    —— badcase 聚类（把逐条看变成按簇看）

一条贯穿全模块的纪律
--------------------
**每一处降级、每一次跳过都要留痕。** 相似度后端降级、样本被护栏拦下、
配对失败 —— 这些如果不记录，飞轮出问题时就只剩下"感觉最近答得不太好"
这一条线索，而这正是本项目一直在治的那类问题。
"""

from flywheel.badcase import (  # noqa: F401
    Cluster,
    ClusterReport,
    cluster_badcases,
    export_clusters,
)
from flywheel.fewshot import (  # noqa: F401
    FewShotLibrary,
    FewShotMatch,
    RecallReport,
    build_library,
    recall_for_injection,
)
from flywheel.preference import (  # noqa: F401
    PreferencePair,
    PreferenceReport,
    build_preference_pairs,
    export_preference_pairs,
)
from flywheel.similarity import (  # noqa: F401
    BACKEND_BGE,
    BACKEND_NGRAM,
    EmbeddingBackend,
    get_backend,
)
from flywheel.store import QASampleStore, SampleGateError, sample_store  # noqa: F401

__all__ = [
    "Cluster", "ClusterReport", "cluster_badcases", "export_clusters",
    "FewShotLibrary", "FewShotMatch", "RecallReport", "build_library",
    "PreferencePair", "PreferenceReport", "build_preference_pairs",
    "export_preference_pairs",
    "BACKEND_BGE", "BACKEND_NGRAM", "EmbeddingBackend", "get_backend",
    "QASampleStore", "SampleGateError", "sample_store",
]
