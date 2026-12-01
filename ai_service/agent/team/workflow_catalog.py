# -*- coding: utf-8 -*-
"""工作流目录：知衡可"提出"的工作流白名单与显式启停。

三道闸里的第一道
----------------
角色闸（``TeamRunPolicy``）回答"这个角色此刻能不能真跑"，注册表闸
（``RoleCatalog``）回答"这个角色与适配器是否已登记"，本模块回答**更前面**
的问题："这条工作流是否已注册、是否被显式开启、调用入口是否被允许"。

三道闸互相独立、任一不过就拒绝，且都不靠"把所有角色 enabled 翻成 true"
来放行。生产默认全关：

    NUTRIPRO_WORKFLOWS_ENABLED=article_candidate_v1

隔离测试用 ``WorkflowCatalog.isolated([...])`` 显式注入，不读写生产配置。

为什么工作流定义写在代码而不是注册表
------------------------------------
``agent_registry.json`` 归注册表线的负责人维护，本轮不碰。工作流是"协调层
自己的编排契约"，先落在这里，便于逐条 review；需要登记到注册表时，把
``describe()`` 的输出交回即可（见 docs/268 的待登记项）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

WORKFLOWS_ENV = "NUTRIPRO_WORKFLOWS_ENABLED"
ARTICLE_WORKFLOW_ID = "article_candidate_v1"
PERSONAL_DIET_WORKFLOW_ID = "personal_diet_record_v1"
PERSONAL_DIET_ADVICE_WORKFLOW_ID = "personal_diet_advice_v1"

# 稳定错误码：拒绝在 dispatcher.submit / run_store.create 之前发生。
ERR_WORKFLOW_UNKNOWN = "WORKFLOW_UNKNOWN"
ERR_WORKFLOW_DISABLED = "WORKFLOW_DISABLED"
ERR_WORKFLOW_NOT_ALLOWED = "WORKFLOW_NOT_ALLOWED"
ERR_WORKFLOW_ENTRY_FORBIDDEN = "WORKFLOW_ENTRY_FORBIDDEN"
ERR_WORKFLOW_CATALOG_INVALID = "WORKFLOW_CATALOG_INVALID"

SCOPE_ADMIN = "admin"
SCOPE_USER = "user"


class WorkflowGateError(RuntimeError):
    """工作流闸拒绝。``code`` 是对调用方的稳定承诺。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class WorkflowStep:
    """工作流中的一个业务步骤。执行器/适配器不在这里，由服务端注册目录解析。"""

    step_id: str
    role_id: str
    depends_on: Tuple[str, ...] = ()


@dataclass(frozen=True)
class WorkflowDefinition:
    """一条已注册工作流的服务端定义。

    ``limits`` 是**整条工作流**的上限（各角色配置预算之和），计划里声明的
    limits 只能更严不能更宽。``revision_steps`` 是"修订时允许重跑的步骤"，
    由服务端声明，不接受请求方指定。
    """

    workflow_id: str
    group: str
    steps: Tuple[WorkflowStep, ...]
    entry_scopes: Tuple[str, ...] = (SCOPE_ADMIN,)
    limits: Mapping[str, int] = None  # type: ignore[assignment]
    max_revision: int = 1
    gate_steps: Tuple[str, ...] = ("verification",)
    revision_steps: Tuple[str, ...] = ("writing", "verification")
    # 正文引用允许的用途；证据可见集按它解析，不接受请求方指定。
    evidence_usage: str = "public_citation"

    def __post_init__(self) -> None:
        if not self.limits:
            object.__setattr__(self, "limits", {"max_tokens": 216000, "max_calls": 20})
        if self.evidence_usage not in {
                "public_citation", "assist_explanation",
                "internal_reference", "numeric_basis"}:
            raise WorkflowGateError(
                ERR_WORKFLOW_CATALOG_INVALID,
                f"未登记的 evidence_usage：{self.evidence_usage}")

    @property
    def step_ids(self) -> Tuple[str, ...]:
        return tuple(step.step_id for step in self.steps)

    @property
    def role_ids(self) -> Tuple[str, ...]:
        return tuple(step.role_id for step in self.steps)

    def step(self, step_id: str) -> Optional[WorkflowStep]:
        for item in self.steps:
            if item.step_id == step_id:
                return item
        return None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "group": self.group,
            "steps": [
                {"step_id": s.step_id, "role_id": s.role_id,
                 "depends_on": list(s.depends_on)}
                for s in self.steps
            ],
            "entry_scopes": list(self.entry_scopes),
            "limits": dict(self.limits),
            "max_revision": self.max_revision,
            "gate_steps": list(self.gate_steps),
            "revision_steps": list(self.revision_steps),
            "evidence_usage": self.evidence_usage,
        }


def _article_candidate_v1() -> WorkflowDefinition:
    # limits 取三份角色配置预算之和（research 24000/6 + writing 160000/8 +
    # verification 32000/6），计划只能在此基础上收窄。
    return WorkflowDefinition(
        workflow_id=ARTICLE_WORKFLOW_ID,
        group="content",
        steps=(
            WorkflowStep("research", "research"),
            WorkflowStep("writing", "writing", depends_on=("research",)),
            WorkflowStep("verification", "verification", depends_on=("writing",)),
        ),
        entry_scopes=(SCOPE_ADMIN,),
        limits={"max_tokens": 216000, "max_calls": 20},
        max_revision=1,
        gate_steps=("verification",),
        revision_steps=("writing", "verification"),
    )


def _personal_diet_record_v1() -> WorkflowDefinition:
    """一餐记录与分析：知衡协调 → 食记解析 → 用户确认 → 膳衡读快照。

    ``intake`` 与 ``nutrition`` 都是只读角色：写库由用户在现有确认卡上完成，
    协调器拿到 ``meal_id`` 后才继续读营养快照。因此这条工作流没有发布门禁、
    没有修订步骤，入口是普通用户（``SCOPE_USER``）。
    """

    return WorkflowDefinition(
        workflow_id=PERSONAL_DIET_WORKFLOW_ID,
        group="personal",
        steps=(
            WorkflowStep("intake", "intake"),
            WorkflowStep("nutrition", "nutrition", depends_on=("intake",)),
        ),
        entry_scopes=(SCOPE_USER,),
        # intake 12000/4 + nutrition 16000/4，计划只能更严（见角色配置）。
        limits={"max_tokens": 28000, "max_calls": 8},
        max_revision=0,
        gate_steps=(),
        revision_steps=(),
        evidence_usage="internal_reference",
    )


def _personal_diet_advice_v1() -> WorkflowDefinition:
    """饮食建议：知衡协调 → 按需读档案 → 膳计出候选 → 服务端安全判定。

    安全判定不是角色：它由服务端确定性规则完成，不占模型预算，也不因为
    "看起来像 Agent"而被塞进角色链。``context`` 只在请求构成饮食建议时
    才派发，且只读档案（不读历史/记忆/模型）。
    """

    return WorkflowDefinition(
        workflow_id=PERSONAL_DIET_ADVICE_WORKFLOW_ID,
        group="personal",
        steps=(
            WorkflowStep("context", "context"),
            WorkflowStep("diet_plan", "diet_plan", depends_on=("context",)),
        ),
        entry_scopes=(SCOPE_USER,),
        # context 8000/1 + diet_plan 20000/2；diet_plan 走真实模型时
        # prompt+输出预留约 10.4k，6000 会在预扣阶段被误判为预算不足。
        # 工作流上限取两份角色预算之和，避免"单步够、总账不够"的自相矛盾。
        limits={"max_tokens": 28000, "max_calls": 3},
        max_revision=0,
        gate_steps=(),
        revision_steps=(),
        evidence_usage="internal_reference",
    )


def registered_workflows() -> Dict[str, WorkflowDefinition]:
    """当前代码里已登记的工作流（与是否开启无关）。"""

    return {
        ARTICLE_WORKFLOW_ID: _article_candidate_v1(),
        PERSONAL_DIET_WORKFLOW_ID: _personal_diet_record_v1(),
        PERSONAL_DIET_ADVICE_WORKFLOW_ID: _personal_diet_advice_v1(),
    }


class WorkflowCatalog:
    """已登记工作流 + 显式启用集合。

    ``enabled`` 只从环境变量或显式注入来，不读注册表、不读请求体：
    "可枚举、可关闭"是它的全部职责。
    """

    def __init__(self, definitions: Optional[Mapping[str, WorkflowDefinition]] = None,
                 enabled: Iterable[str] = ()) -> None:
        self._definitions: Dict[str, WorkflowDefinition] = dict(
            definitions if definitions is not None else registered_workflows())
        self._enabled = frozenset(
            str(item).strip() for item in enabled if str(item).strip())

    # ---------------- 构造 ----------------

    @classmethod
    def from_env(cls, environ: Optional[Mapping[str, str]] = None) -> "WorkflowCatalog":
        import os

        env = os.environ if environ is None else environ
        raw = str(env.get(WORKFLOWS_ENV, "") or "")
        names = [part.strip() for part in raw.split(",") if part.strip()]
        return cls(enabled=names)

    @classmethod
    def isolated(cls, workflow_ids: Iterable[str] = (ARTICLE_WORKFLOW_ID,),
                 definitions: Optional[Mapping[str, WorkflowDefinition]] = None
                 ) -> "WorkflowCatalog":
        """隔离测试授权：只注入内存，不改任何生产配置。"""

        return cls(definitions=definitions, enabled=workflow_ids)

    # ---------------- 查询 ----------------

    def get(self, workflow_id: str) -> Optional[WorkflowDefinition]:
        return self._definitions.get(str(workflow_id or "").strip())

    def is_enabled(self, workflow_id: str) -> bool:
        return str(workflow_id or "").strip() in self._enabled

    def enabled_ids(self) -> Tuple[str, ...]:
        # 只回已登记的：环境变量里写了未注册的名字不算"开启"。
        return tuple(sorted(wf for wf in self._enabled if wf in self._definitions))

    def all_ids(self) -> Tuple[str, ...]:
        return tuple(sorted(self._definitions))

    def describe(self) -> Dict[str, Any]:
        return {
            "workflows": [
                dict(self._definitions[wf].as_dict(), enabled=self.is_enabled(wf))
                for wf in self.all_ids()
            ],
            "enabled": list(self.enabled_ids()),
            "source": WORKFLOWS_ENV,
        }

    # ---------------- 闸门 ----------------

    def require(self, workflow_id: str, *, scope: str = SCOPE_ADMIN,
                allowed: Optional[Iterable[str]] = None) -> WorkflowDefinition:
        """按"注册 → 开启 → 服务端允许 → 入口允许"顺序判定。

        所有异常都在任何出站调用与落库之前抛出。
        """

        wf = self.get(workflow_id)
        if wf is None:
            raise WorkflowGateError(
                ERR_WORKFLOW_UNKNOWN, f"工作流 {workflow_id!r} 未注册")
        if not self.is_enabled(wf.workflow_id):
            raise WorkflowGateError(
                ERR_WORKFLOW_DISABLED,
                f"工作流 {wf.workflow_id} 未开启（需显式配置 {WORKFLOWS_ENV}）")
        if allowed is not None and wf.workflow_id not in set(allowed):
            raise WorkflowGateError(
                ERR_WORKFLOW_NOT_ALLOWED, f"工作流 {wf.workflow_id} 不在服务端允许列表")
        if scope not in wf.entry_scopes:
            raise WorkflowGateError(
                ERR_WORKFLOW_ENTRY_FORBIDDEN,
                f"工作流 {wf.workflow_id} 不允许通过 {scope} 入口调用")
        return wf
