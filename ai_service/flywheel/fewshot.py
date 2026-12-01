# -*- coding: utf-8 -*-
"""数据飞轮**一级产出**：few-shot 样本库与自动注入。

为什么一级最值得做
------------------
"数据飞轮"常被等同于"要微调" —— 那是三级。一级不需要训练、不需要 GPU，
明天就能见效，而且**同时改善检索质量**：

    历史优质回答（👍）→ 建库 → 新问题与库内问题算相似度
      → 超阈值就把历史回答作为参考注入 prompt → 模型照着好答案的口径回答

本模块只负责"选样本 + 渲染成可注入的文本块"，不改变模型、不改 prompt 模板结构。
**注入与否、注入了几条、用哪个相似度后端**都返回给调用方，由调用方写进 trace ——
否则"某天回答变好/变差"无法归因到飞轮。

三条安全约束
------------
1. **只用 👍 样本**（``rating == up``）。👎 是 badcase，进二级/聚类，不进 few-shot。
2. **注入前复跑护栏**：库里可能有历史遗留的危险样本（入库时护栏已查一次，
   但规则会更新）。被 block 的样本**跳过并计数**，不透传。
3. **注入内容不覆盖系统指令**：渲染成"参考"区块并显式声明"仅供参考、
   如与安全要求冲突以安全要求为准"。
"""

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from flywheel.similarity import get_backend

logger = logging.getLogger(__name__)

DEFAULT_TOP_K = 2
DEFAULT_MAX_PER_ITEM = 400      # 单条样本注入的最大字符数（防超长样本挤爆上下文）
DEFAULT_MAX_BLOCK = 1200        # 整个参考区块的上限


@dataclass
class FewShotMatch:
    """一条召回结果。"""

    question: str
    answer: str
    score: float
    sample_id: Optional[int] = None
    func_type: str = ""
    trace_id: str = ""


@dataclass
class RecallReport:
    """召回过程的完整留痕 —— 全部字段都会被写进 trace。"""

    matches: List[FewShotMatch] = field(default_factory=list)
    backend: str = ""
    degraded: bool = False
    min_sim: float = 0.0
    considered: int = 0
    skipped_guard: int = 0

    @property
    def injected(self) -> int:
        return len(self.matches)

    @property
    def top_score(self) -> float:
        return max((m.score for m in self.matches), default=0.0)

    def trace_fields(self) -> Dict[str, Any]:
        """写进 trace 的字段。

        ⚠️ 这些键**必须**同时存在于 ``observability/trace.py`` 的
        ``_TABLE_DDL`` / ``_FIELDS`` / ``_COLUMN_TYPES`` 三处，
        否则会被白名单静默丢弃 —— "注入了但 trace 里查不到"，
        等于飞轮的效果无法归因。有测试钉死这一点。
        """
        return {
            "flywheel_backend": self.backend,
            "flywheel_degraded": 1 if self.degraded else 0,
            "flywheel_considered": self.considered,
            "flywheel_fewshot_injected": self.injected,
            "flywheel_fewshot_top_score": round(self.top_score, 3),
            "flywheel_min_sim": round(self.min_sim, 3),
            "flywheel_skipped_guard": self.skipped_guard,
        }


class FewShotLibrary:
    """few-shot 样本库。

    Args:
        samples: 样本列表（通常是 ``QASampleStore.good_samples()`` 的结果）。
        min_sim: 相似度阈值；``None`` 时按后端类型取默认值。
        top_k: 最多注入几条。
        backend: 相似度后端；``None`` 时用全局默认（BGE 优先，可降级）。
    """

    def __init__(self, samples: Sequence[Dict[str, Any]] = (),
                 *, min_sim: Optional[float] = None,
                 top_k: int = DEFAULT_TOP_K,
                 backend=None,
                 guard_check: bool = True):
        self.samples = [s for s in samples
                        if (s.get("rating") or "").strip().lower() == "up"
                        and (s.get("question") or "").strip()
                        and (s.get("answer") or "").strip()]
        self.top_k = max(1, int(top_k))
        self.backend = backend or get_backend()
        self.min_sim = (float(min_sim) if min_sim is not None
                        else self.backend.min_sim())
        self.guard_check = guard_check
        self._rejected_total = 0

    # ---- 构建 ----
    @classmethod
    def from_store(cls, store, **kwargs) -> "FewShotLibrary":
        return cls(store.good_samples(), **kwargs)

    @property
    def size(self) -> int:
        return len(self.samples)

    # ---- 召回 ----
    def recall(self, query: str, *, func_type: str = "",
               crowd: str = "") -> RecallReport:
        """按相似度召回。返回带完整留痕的 :class:`RecallReport`。

        过滤顺序是刻意的：**先按函数类型粗筛，再算相似度** ——
        拿"减脂食谱"的好答案去给"孕期饮食"当模板是危险的，
        即使字面很像。同类型才比较。
        """
        report = RecallReport(backend=self.backend.name,
                              degraded=bool(getattr(self.backend, "degraded", False)),
                              min_sim=self.min_sim)
        query = (query or "").strip()
        if not query or not self.samples:
            return report

        # ⚠️ 空 func_type 的样本会被**具名** func_type（"qa" 等）全部滤掉 ——
        # 且 pool 为空时提前返回、连相似度都不算，失败完全静默。
        # 2026-10-14 回填的 236 条样本即因此全员不可召回（写入时告警见 store.add）。
        pool = [s for s in self.samples
                if not func_type or (s.get("func_type") or "") == func_type]
        if not pool:
            return report
        report.considered = len(pool)

        scores = self.backend.similarity(query, [s["question"] for s in pool])
        ranked = sorted(zip(pool, scores), key=lambda p: -p[1])

        for sample, score in ranked:
            if len(report.matches) >= self.top_k:
                break
            if score < self.min_sim:
                continue
            if self.guard_check and not self._sample_passes_guard(sample):
                report.skipped_guard += 1
                self._rejected_total += 1
                continue
            report.matches.append(FewShotMatch(
                question=sample["question"], answer=sample["answer"],
                score=float(score), sample_id=sample.get("id"),
                func_type=sample.get("func_type") or "",
                trace_id=sample.get("trace_id") or ""))
        return report

    @staticmethod
    def _sample_passes_guard(sample: Dict[str, Any]) -> bool:
        """注入前的护栏复查。**护栏不可用时跳过该样本**（宁缺勿滥）。

        库里混进危险答案的后果比"少注入一条"严重得多：它会被反复注入到
        未来的回答里，把一次性错误变成系统性行为。
        """
        try:
            from agent.validators.safety_interceptor import safety_interceptor
            answer = sample.get("answer") or ""
            crowd = sample.get("crowd") or ""
            return safety_interceptor.check(answer, crowd, None).get("level") != "block"
        except Exception as e:
            logger.warning("注入前护栏不可用，跳过该样本：%s", e)
            return False

    # ---- 渲染 ----
    def render_block(self, report: RecallReport) -> str:
        """把召回结果渲染成可注入的参考区块。无命中时返回空串。"""
        if not report.matches:
            return ""
        lines = ["【历史优质回答参考】",
                 "以下是本院对相似问题的回答，**仅供参考**；",
                 "如与安全要求或用户当前情况冲突，以安全要求为准。", ""]
        total = 0
        for i, m in enumerate(report.matches, start=1):
            answer = m.answer
            if len(answer) > DEFAULT_MAX_PER_ITEM:
                answer = answer[:DEFAULT_MAX_PER_ITEM] + "…"
            chunk = f"（{i}）问：{m.question}\n答：{answer}\n"
            if total + len(chunk) > DEFAULT_MAX_BLOCK:
                break
            lines.append(chunk)
            total += len(chunk)
        return "\n".join(lines).strip()

    def recall_block(self, query: str, *, func_type: str = "",
                     crowd: str = "") -> tuple:
        """便捷组合：返回 ``(注入文本, 留痕报告)``。"""
        report = self.recall(query, func_type=func_type, crowd=crowd)
        return self.render_block(report), report


def build_library(*, min_sim: Optional[float] = None,
                  top_k: Optional[int] = None,
                  backend=None,
                  store=None) -> Optional[FewShotLibrary]:
    """从样本库构建（读配置）。关闭或库为空时返回 ``None``。

    ``store`` 为空时用全局样本库。**显式传入是必要的** —— 否则调用方
    自己打开的那个库与这里读的库可能不是同一个，表现为
    "库统计明明有 👍，一级却说没有样本"（跑报告时真的踩到过）。
    """
    try:
        from config.settings import settings
        if not getattr(settings, "FLYWHEEL_ENABLED", True):
            return None
        if min_sim is None:
            min_sim = getattr(settings, "FLYWHEEL_FEWSHOT_MIN_DIRECT_SIM", None)
        if top_k is None:
            top_k = int(getattr(settings, "FLYWHEEL_FEWSHOT_TOPK",
                                DEFAULT_TOP_K))
    except Exception:  # pragma: no cover
        logger.debug("fewshot topk 设置读取失败，用默认值")
        pass

    if store is None:
        from flywheel.store import sample_store
        store = sample_store
    samples = store.good_samples()
    if not samples:
        return None

    lib = FewShotLibrary(samples, backend=backend, top_k=top_k or DEFAULT_TOP_K)
    # 配置里的阈值只在该后端下有意义时才采用：BGE 与 ngram 的量纲不同，
    # 用错了会把不该放的样本放进来。
    if min_sim is not None and lib.backend.name == "bge":
        lib.min_sim = float(min_sim)
    return lib


def recall_for_injection(query: str, *, func_type: str = "",
                         crowd: str = "") -> str:
    """召回可注入的 few-shot 文本块，并把留痕写进 trace —— **两条注入路径的唯一收口**。

    调用方：
    - ``agent.orchestrator._get_fewshot_context``（旧流水线，force_fallback 时）
    - ``services.mode_router._inject_fewshot``（A 层本地改写/生成）

    为什么必须收口在一处：同一段"开关判断 → 建库 → 召回 → 写 trace"被写两遍，
    两份迟早漂移。漂移的代价不是代码难看，而是**指标只统计到其中一条路径** ——
    第 9 轮刚建立的 ``flywheel_*`` 指标正是靠 trace 字段派生，
    A 层自建一份而不写 trace 时，"飞轮对 A 层到底有没有效果"就无法归因。

    返回：可注入文本（开关关闭 / 库为空 / 无命中 / 任何异常 → 空串）。
    trace 写入只在**真实注入时**发生（保持与既有 orchestrator 口径一致）；
    本函数绝不抛出 —— 飞轮是增益，不是依赖。
    """
    try:
        from config.settings import settings
        if not getattr(settings, "FLYWHEEL_ENABLED", True):
            return ""
        library = build_library()
        if library is None or library.size == 0:
            return ""
        block, report = library.recall_block(
            query, func_type=func_type, crowd=crowd)
        if report.injected:
            try:
                from observability import add_trace_fields
                add_trace_fields(**report.trace_fields())
            except Exception:
                logger.debug("fewshot trace 留痕失败（不影响注入）")
                pass  # 观测不得影响主链路
        return block or ""
    except Exception as e:      # 飞轮故障绝不影响主链路
        logger.debug("few-shot 注入跳过：%s", e)
        return ""
