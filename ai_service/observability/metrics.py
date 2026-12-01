# -*- coding: utf-8 -*-
"""轻量指标层（Prometheus 文本格式，零外部依赖）。

为什么不用 ``prometheus_client``
--------------------------------
本服务刻意保持轻量：``prometheus_client`` 只为渲染一段文本，却引入一个运行时依赖，
且它的注册表是**全局单例**，与"测试可实例化独立对象"的风格冲突。
这里用约 150 行实现 Counter / Histogram 两个原语，覆盖本项目全部需求。

设计要点
--------
1. **单一收口点**：指标不由各业务代码各自累加，而是统一从**最终 trace 字段**派生
   （见 ``record_from_trace``）。理由是 trace 字段是各阶段（检索 / 路由 / 护栏）
   已经汇集的唯一事实来源 —— 再散埋一遍必然导致"指标与 trace 对不上"。
2. **线程安全**：写入加锁。FastAPI 的同步路由跑在线程池，写入必然并发。
3. **标签基数受控**：``path`` 经 ``normalize_path`` 归一化，避免
   ``/traces/abc123`` 这类路径把标签基数打爆（Prometheus 最经典的翻车方式）。
4. **不为指标牺牲可用性**：任何异常都被吞掉，指标失败绝不影响请求。
"""

import logging
import re
import threading
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

_LOCK = threading.RLock()

# 延迟分桶（秒）：覆盖从缓存命中到本地 7B 模型兜底的全区间
_DEFAULT_BUCKETS: Tuple[float, ...] = (
    0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 8.0, 15.0, 30.0, 60.0, 120.0,
)

# 检索命中条数分桶
_RETRIEVAL_BUCKETS: Tuple[float, ...] = (0, 1, 2, 3, 4, 5, 8, 13, 21)

# 路径归一化：把 ID 段替换为占位符，控制标签基数。
# 必须用**单次交替匹配**且**长模式在前** —— 若拆成两条正则先后执行，
# `/00000000000a` 会先被数字规则截成 `/{id}a`，十六进制规则再也匹配不到，
# 于是每个 ID 仍各自生成一个时间序列（本模块的单测专门守住这一点）。
_PATH_ID_RE = re.compile(r"/(?:[0-9a-fA-F]{8,}|\d+)")


def normalize_path(path: Optional[str]) -> str:
    """归一化请求路径，避免高基数标签。

    ``/api/v1/observability/traces/deadbeef1234`` → ``/api/v1/observability/traces/{id}``

    否则每个 trace_id 都会生成一个独立时间序列，把 Prometheus 内存打爆。
    """
    if not path:
        return "unknown"
    return _PATH_ID_RE.sub("/{id}", str(path))


def _escape_label(value: Any) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _num(value: float) -> str:
    """数值格式化：整数不输出小数点，与 Prometheus 惯例一致。"""
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return repr(float(value))


def _fmt_labels(labels: Dict[str, Any]) -> str:
    if not labels:
        return ""
    inner = ",".join(f'{k}="{_escape_label(v)}"' for k, v in sorted(labels.items()))
    return "{" + inner + "}"


def _key(label_names: Sequence[str], labels: Dict[str, Any]) -> Tuple[str, ...]:
    """按声明的标签顺序取键，保证同一组标签只落一个序列。

    缺失标签补空串而非报错 —— 埋点不该因为少传一个标签就抛异常。
    """
    return tuple(str(labels.get(name, "")) for name in label_names)


class Counter:
    """单调递增计数器。"""

    def __init__(self, name: str, help_text: str, label_names: Sequence[str] = ()):
        self.name = name
        self.help = help_text
        self.label_names = tuple(label_names)
        self._values: Dict[Tuple[str, ...], float] = {}

    def inc(self, value: float = 1.0, **labels: Any) -> None:
        key = _key(self.label_names, labels)
        with _LOCK:
            self._values[key] = self._values.get(key, 0.0) + float(value)

    def value(self, **labels: Any) -> float:
        key = _key(self.label_names, labels)
        with _LOCK:
            return self._values.get(key, 0.0)

    def total(self) -> float:
        with _LOCK:
            return sum(self._values.values())

    def reset(self) -> None:
        with _LOCK:
            self._values.clear()

    def render(self) -> List[str]:
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} counter"]
        with _LOCK:
            items = sorted(self._values.items())
        for key, value in items:
            labels = dict(zip(self.label_names, key))
            lines.append(f"{self.name}{_fmt_labels(labels)} {_num(value)}")
        return lines


class Histogram:
    """累积直方图（含 ``_sum`` 与 ``_count``，可直接算分位）。"""

    def __init__(self, name: str, help_text: str, label_names: Sequence[str] = (),
                 buckets: Sequence[float] = _DEFAULT_BUCKETS):
        self.name = name
        self.help = help_text
        self.label_names = tuple(label_names)
        self.buckets = tuple(sorted(float(b) for b in buckets))
        # key -> [各桶计数..., sum, count]
        self._values: Dict[Tuple[str, ...], List[float]] = {}

    def observe(self, value: float, **labels: Any) -> None:
        key = _key(self.label_names, labels)
        try:
            observed = float(value)
        except (TypeError, ValueError):
            return
        with _LOCK:
            row = self._values.get(key)
            if row is None:
                row = [0.0] * (len(self.buckets) + 2)
                self._values[key] = row
            for index, upper in enumerate(self.buckets):
                if observed <= upper:
                    row[index] += 1.0
            row[-2] += observed
            row[-1] += 1.0

    def count(self, **labels: Any) -> float:
        key = _key(self.label_names, labels)
        with _LOCK:
            row = self._values.get(key)
            return row[-1] if row else 0.0

    def reset(self) -> None:
        with _LOCK:
            self._values.clear()

    def render(self) -> List[str]:
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} histogram"]
        with _LOCK:
            items = sorted(self._values.items())
        for key, row in items:
            labels = dict(zip(self.label_names, key))
            for index, upper in enumerate(self.buckets):
                bucket_labels = dict(labels, le=_num(upper))
                lines.append(f"{self.name}_bucket{_fmt_labels(bucket_labels)} {_num(row[index])}")
            inf_labels = dict(labels, le="+Inf")
            lines.append(f"{self.name}_bucket{_fmt_labels(inf_labels)} {_num(row[-1])}")
            lines.append(f"{self.name}_sum{_fmt_labels(labels)} {_num(row[-2])}")
            lines.append(f"{self.name}_count{_fmt_labels(labels)} {_num(row[-1])}")
        return lines


class Gauge:
    """瞬时值（如队列深度、当前激活版本数）。"""

    def __init__(self, name: str, help_text: str, label_names: Sequence[str] = ()):
        self.name = name
        self.help = help_text
        self.label_names = tuple(label_names)
        self._values: Dict[Tuple[str, ...], float] = {}

    def set(self, value: float, **labels: Any) -> None:
        key = _key(self.label_names, labels)
        with _LOCK:
            self._values[key] = float(value)

    def render(self) -> List[str]:
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} gauge"]
        with _LOCK:
            items = sorted(self._values.items())
        for key, value in items:
            labels = dict(zip(self.label_names, key))
            lines.append(f"{self.name}{_fmt_labels(labels)} {_num(value)}")
        return lines


# ----------------------------------------------------------------------
# 指标定义（本项目全集）
# ----------------------------------------------------------------------

REQUEST_DURATION = Histogram(
    "ai_request_duration_seconds",
    "端到端请求耗时（秒），按路由与状态码分组",
    ("method", "path", "status", "route", "degraded"),
)

REQUESTS_TOTAL = Counter(
    "ai_requests_total",
    "请求总数，按路由、状态码、是否降级分组",
    ("method", "path", "status", "route", "degraded"),
)

GUARD_DECISION_TOTAL = Counter(
    "ai_guard_decision_total",
    "护栏裁决数。block 率是「模型漂移」与「规则误伤」的公共探针",
    ("decision", "source", "func_type"),
)

ROUTE_TOTAL = Counter(
    "ai_route_total",
    "实际执行路由分布（含 C_direct_fallback_local 等降级路径）",
    ("route", "degraded"),
)

CLOUD_CALL_TOTAL = Counter(
    "ai_cloud_call_total",
    "云端模型调用结果",
    ("result",),
)

TOKENS_TOTAL = Counter(
    "ai_tokens_total",
    "token 消耗量，按 provider（local/cloud）分组",
    ("provider",),
)

# 「调了模型但没记 token」的次数。
#
# 为什么不把缺失算成 0：`token=0` 表示"这次没花钱"，`token=null` 表示
# "不知道花了多少"。混成一个数，成本会**系统性偏低**，而且永远发现不了
# 记账漏了 —— 唯一能看出来的信号就是"这个数一直很稳"，但那也可能只是
# 因为大家都在用便宜模型。
# 单独计数之后，`ai_tokens_missing_total` 一涨就说明有调用没记账。
TOKENS_MISSING_TOTAL = Counter(
    "ai_tokens_missing_total",
    "调了模型但没有 token 记账的次数（缺失 ≠ 0）",
    ("provider",),
)

RETRIEVAL_HITS = Histogram(
    "ai_retrieval_hits",
    "单次请求命中知识库条数",
    (),
    _RETRIEVAL_BUCKETS,
)

FEEDBACK_TOTAL = Counter(
    "ai_feedback_total",
    "用户反馈数，按评分与归因原因分组",
    ("rating", "reason"),
)

VALIDATION_ISSUES_TOTAL = Counter(
    "ai_validation_issues_total",
    "校验组件发现问题数，按严重度分组",
    ("severity",),
)

# ----------------------------------------------------------------------
# 数据飞轮一级（few-shot 注入）可观测
# ----------------------------------------------------------------------
# 设计要点：飞轮是「增益而非依赖」，运行时已经把注入情况写进 trace 的
# flywheel_* 字段（见 ``agent/orchestrator._get_fewshot_context`` +
# ``flywheel.fewshot.RecallReport.trace_fields``）。但 ``/metrics`` 一直没
# 聚合这些字段 —— 于是「系统在从数据里变好」这件事在仪表盘上完全不可见。
# 这里把同一份 trace 字段翻译成计数器，与护栏 / 检索保持同一套「单一收口点」哲学。

FLYWHEEL_CONSIDERED_TOTAL = Counter(
    "ai_flywheel_considered_total",
    "数据飞轮一级被考虑的次数：样本库非空且已开启（飞轮是否真的在工作）",
    (),
)

FLYWHEEL_INJECTED_TOTAL = Counter(
    "ai_flywheel_injected_total",
    "飞轮注入的 few-shot 样本总条数（按每次注入的条数累加，看飞轮贡献了多少参考）",
    (),
)

FLYWHEEL_DEGRADED_TOTAL = Counter(
    "ai_flywheel_degraded_total",
    "飞轮相似度后端静默降级次数（fallback 到弱化后端，召回质量下降却不报错）",
    (),
)

FLYWHEEL_SKIPPED_GUARD_TOTAL = Counter(
    "ai_flywheel_skipped_guard_total",
    "飞轮召回的样本因触发护栏而被跳过的次数（召回质量或安全性的红绿灯）",
    (),
)

FLYWHEEL_TOP_SCORE = Histogram(
    "ai_flywheel_top_score",
    "飞轮注入样本的最高相似度（0~1），衡量召回质量与「这次注入靠不靠谱」",
    (),
    (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0),
)

# 降级路径识别：route 取值中出现这些标记即视为已降级
_DEGRADED_MARKERS = ("fallback", "degraded", "_failed", "local_rule")

_ALL_METRICS: Tuple[Any, ...] = (
    REQUEST_DURATION, REQUESTS_TOTAL, GUARD_DECISION_TOTAL, ROUTE_TOTAL,
    CLOUD_CALL_TOTAL, TOKENS_TOTAL, TOKENS_MISSING_TOTAL, RETRIEVAL_HITS,
    FEEDBACK_TOTAL,
    VALIDATION_ISSUES_TOTAL,
    FLYWHEEL_CONSIDERED_TOTAL, FLYWHEEL_INJECTED_TOTAL,
    FLYWHEEL_DEGRADED_TOTAL, FLYWHEEL_SKIPPED_GUARD_TOTAL, FLYWHEEL_TOP_SCORE,
)


def is_degraded_route(route: Optional[str]) -> bool:
    """判断路由是否为降级路径。"""
    if not route:
        return False
    lowered = str(route).lower()
    return any(marker in lowered for marker in _DEGRADED_MARKERS)


def render_all() -> str:
    """渲染全部指标为 Prometheus 文本格式。"""
    lines: List[str] = []
    for metric in _ALL_METRICS:
        try:
            lines.extend(metric.render())
        except Exception as e:  # pragma: no cover - 指标渲染失败不得影响抓取
            logger.debug("[metrics] 渲染 %s 失败（已忽略）: %s", getattr(metric, "name", "?"), e)
    return "\n".join(lines) + "\n"


def reset_all() -> None:
    """清空全部指标（单测用）。"""
    for metric in _ALL_METRICS:
        metric.reset()


def record_from_trace(fields: Dict[str, Any], duration_s: Optional[float] = None) -> None:
    """**单一收口点**：把一份已汇总的 trace 字段翻译成指标。

    由 ``observability.trace.end_trace`` 调用，因此所有业务代码只需照常
    ``add_trace_fields(...)``，指标自动获得，无需二次埋点。

    任何异常都被吞掉 —— 指标是观测手段，不能成为可用性单点。
    """
    try:
        data = dict(fields or {})
        route = data.get("route") or "unknown"
        degraded = is_degraded_route(data.get("route"))
        method = data.get("method") or "UNKNOWN"
        path = normalize_path(data.get("path"))
        status = data.get("status")
        status_label = str(status) if status is not None else "unknown"

        REQUESTS_TOTAL.inc(1, method=method, path=path, status=status_label,
                           route=route, degraded=str(degraded).lower())

        if duration_s is not None:
            REQUEST_DURATION.observe(
                duration_s, method=method, path=path, status=status_label,
                route=route, degraded=str(degraded).lower(),
            )

        if data.get("route"):
            ROUTE_TOTAL.inc(1, route=route, degraded=str(degraded).lower())

        if data.get("guard_decision"):
            GUARD_DECISION_TOTAL.inc(
                1,
                decision=str(data.get("guard_decision")),
                source=str(data.get("guard_source") or "unknown"),
                func_type=str(data.get("guard_func_type") or "unknown"),
            )

        if data.get("retrieved_count") is not None:
            RETRIEVAL_HITS.observe(data.get("retrieved_count"))

        cloud_tokens = data.get("cloud_tokens")
        local_tokens = data.get("local_tokens")
        provider = str(data.get("provider") or "")
        if cloud_tokens is None and local_tokens is None:
            # 缺失 ≠ 0。只有"确实调了模型"（provider 有值）才算漏记，
            # 纯规则路由/缓存命中本来就不该有 token，不能一起算进去。
            if provider in ("cloud", "local"):
                TOKENS_MISSING_TOTAL.inc(1, provider=provider)
        else:
            if cloud_tokens:
                TOKENS_TOTAL.inc(int(cloud_tokens), provider="cloud")
            if local_tokens:
                TOKENS_TOTAL.inc(int(local_tokens), provider="local")

        validation_error = data.get("validation_error")
        if validation_error:
            VALIDATION_ISSUES_TOTAL.inc(1, severity="error")

        # 数据飞轮一级：飞轮是否在工作、注入了几条、召回质量如何、是否降级。
        # 与护栏 / 检索共用「单一收口点」哲学 —— 业务代码只需照常 add_trace_fields，
        # 指标自动派生，无需二次埋点（否则必然出现指标与 trace 对不上的漂移）。
        if data.get("flywheel_considered"):
            FLYWHEEL_CONSIDERED_TOTAL.inc(1)
            injected = data.get("flywheel_fewshot_injected") or 0
            if injected:
                FLYWHEEL_INJECTED_TOTAL.inc(injected)
                top_score = data.get("flywheel_fewshot_top_score")
                if top_score is not None:
                    FLYWHEEL_TOP_SCORE.observe(top_score)
            if data.get("flywheel_degraded"):
                FLYWHEEL_DEGRADED_TOTAL.inc(1)
            if data.get("flywheel_skipped_guard"):
                FLYWHEEL_SKIPPED_GUARD_TOTAL.inc(1)
    except Exception as e:  # pragma: no cover
        logger.debug("[metrics] record_from_trace 失败（已忽略）: %s", e)


def record_cloud_call(ok: bool) -> None:
    """记录一次云端模型调用结果（供 llm 层调用）。"""
    try:
        CLOUD_CALL_TOTAL.inc(1, result="ok" if ok else "fail")
    except Exception:  # pragma: no cover
        pass


def record_feedback(rating: str, reason: str = "") -> None:
    """记录一次用户反馈。"""
    try:
        FEEDBACK_TOTAL.inc(1, rating=rating, reason=reason or "unspecified")
    except Exception:  # pragma: no cover
        pass
