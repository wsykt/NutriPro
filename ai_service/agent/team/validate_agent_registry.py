#!/usr/bin/env python3
"""agent_registry.json 静态校验器（schema 2.0）。

只做静态解析与比对，不导入业务模块、不执行 Agent、不触碰数据库。
用法：
    python ai_service/agent/team/validate_agent_registry.py [--registry 路径]

校验项：
 1. agent_id 重复 / 限定 id 非法 / 必填字段缺失；
 2. 工具路径是否能在现有代码中解析到真实模块、类或函数（AST 解析）；
 3. 权限动作是否落在 docs/203 的 AccessAction 矩阵内；
 4. 输入输出结构是否与各组 config、适配器 run(inputs, ctx) 及 inputs.get("字段") 一致；
 5. 注册表与 roles/*/configs/*.json 的双向比对（预算、action、adapter、工具、失败处理）；
 6. 同名角色的 name_conflicts 声明与工作流绑定；确定性程序的 model_calls=0；
 7. workflows 层级：步骤角色必须在册、门禁步骤不可缺、入口能力不越界、默认必须关闭。
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

TEAM_DIR = Path(__file__).resolve().parent
AI_SERVICE_ROOT = TEAM_DIR.parents[1]
PROJECT_ROOT = AI_SERVICE_ROOT.parent
DEFAULT_REGISTRY = TEAM_DIR / "agent_registry.json"
DOC_203 = PROJECT_ROOT / "docs" / "203-身份与权限统一校验-2026-11-14.md"

SCHEMA_TYPES = {"string", "integer", "number", "boolean", "object", "array", "null", "any"}
FAILURE_ACTIONS = {"stop", "partial", "fail", "handoff", "escalate", "retry", "clarify"}
RUNTIME_KINDS = {"model", "deterministic"}
IMPLEMENTATION_STATUSES = {"built", "partial", "not_built", "coordinator"}
PRIMITIVE_TOKENS = {"str", "int", "float", "bool", "bool_", "bytes"}
AGENT_ID_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)?$")


class Report:
    def __init__(self) -> None:
        self.errors: List[Dict[str, str]] = []
        self.warnings: List[Dict[str, str]] = []
        self.registered: List[Dict[str, str]] = []

    def error(self, agent: str, field: str, message: str) -> None:
        self.errors.append({"agent": agent, "field": field, "message": message})

    def warn(self, agent: str, field: str, message: str) -> None:
        self.warnings.append({"agent": agent, "field": field, "message": message})

    def register(self, agent: str, field: str, message: str) -> None:
        """已在注册表里显式登记的差异，既不算错误也不重复告警。"""
        self.registered.append({"agent": agent, "field": field, "message": message})

    def dump(self) -> None:
        for title, items in (("错误", self.errors), ("警告", self.warnings), ("已登记差异", self.registered)):
            if not items:
                continue
            print(f"\n[{title}] {len(items)} 条")
            for item in items:
                print(f"  - agent={item['agent']} field={item['field']}: {item['message']}")


def load_access_actions(path: Path, report: Report) -> set:
    if not path.is_file():
        report.error("registry", "permission_source", f"找不到权限矩阵文件：{path}")
        return set()
    text = path.read_text(encoding="utf-8")
    actions = set()
    in_matrix = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("| 动作 |") and "本人" in stripped:
            in_matrix = True
            continue
        if in_matrix:
            if not stripped.startswith("|"):
                break
            matched = re.match(r"^\|\s*`([A-Z][A-Z_]+)`\s*\|", stripped)
            if matched:
                actions.add(matched.group(1))
    if not actions:
        report.error("registry", "permission_source", "docs/203 中未解析到任何权限动作，矩阵格式可能已变化")
    return actions


class SourceCache:
    def __init__(self) -> None:
        self._trees: Dict[Path, ast.Module] = {}

    def tree(self, path: Path) -> ast.Module:
        if path not in self._trees:
            self._trees[path] = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        return self._trees[path]


def resolve_module_path(dotted: str) -> Optional[Tuple[Path, List[str]]]:
    parts = dotted.split(".")
    for split in range(len(parts), 0, -1):
        module = ".".join(parts[:split])
        relative = module.replace(".", "/")
        for candidate in (AI_SERVICE_ROOT / f"{relative}.py", AI_SERVICE_ROOT / relative / "__init__.py"):
            if candidate.is_file():
                return candidate, parts[split:]
    return None


def _module_parts(file_path: Path) -> List[str]:
    rel = file_path.resolve().relative_to(AI_SERVICE_ROOT.resolve())
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return parts


def _imported_dotted(tree: ast.Module, name: str, file_path: Optional[Path]) -> Optional[str]:
    """解析 `name` 是否为 import 进来的符号，返回其完整点分路径。"""
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*" or (alias.asname or alias.name) != name:
                    continue
                base = node.module or ""
                if node.level:
                    if file_path is None:
                        return None
                    parts = _module_parts(file_path)
                    if file_path.name != "__init__.py":
                        parts = parts[:-1]
                    drop = node.level - 1
                    if drop:
                        parts = parts[: max(0, len(parts) - drop)]
                    if not parts and not base:
                        return None
                    return ".".join((parts + ([base] if base else [])) + [alias.name])
                return f"{base}.{alias.name}" if base else None
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if (alias.asname or alias.name.split(".")[0]) == name:
                    return alias.name
    return None


def resolve_attribute(
    tree: ast.Module,
    chain: List[str],
    file_path: Optional[Path] = None,
    seen: Optional[Set[str]] = None,
) -> Tuple[Optional[ast.AST], bool, bool, Optional[str]]:
    """返回 (节点, 是否类方法, 是否为类, 错误信息)。

    支持 `from x import y` 的别名跟随：工具路径指向的是 y，但 y 在 x 中定义。
    """
    if not chain:
        return None, False, False, "路径只指向模块，没有类或函数"
    seen = set() if seen is None else seen
    body: List[ast.stmt] = list(tree.body)
    in_class = False
    for index, name in enumerate(chain):
        is_last = index == len(chain) - 1
        if not in_class and not is_last:
            node = next((n for n in body if isinstance(n, ast.ClassDef) and n.name == name), None)
            if node is not None:
                body = list(node.body)
                in_class = True
                continue
        if not in_class and is_last:
            klass = next((n for n in body if isinstance(n, ast.ClassDef) and n.name == name), None)
            if klass is not None:
                return klass, False, True, None
        func = next(
            (n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name),
            None,
        )
        if func is None:
            dotted = _imported_dotted(tree, name, file_path)
            if dotted and dotted not in seen:
                seen.add(dotted)
                resolved = resolve_module_path(dotted)
                rest = (resolved[1] if resolved else []) + list(chain[index + 1:])
                if resolved is not None and rest:
                    return resolve_attribute(
                        SourceCache().tree(resolved[0]), rest, resolved[0], seen
                    )
                if resolved is not None:
                    return None, False, False, f"`{dotted}` 是模块，没有可调用对象"
            kind = "类" if not in_class and not is_last else "属性"
            return None, in_class, False, f"{kind} `{name}` 不存在"
        if not is_last:
            return None, in_class, False, f"`{name}` 是函数，不是可继续下钻的类"
        return func, in_class, False, None
    return None, in_class, False, "路径解析失败"


def extract_signature(func: ast.AST, in_class: bool) -> Dict[str, Any]:
    assert isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef))
    decorators = {ast.unparse(d).split("(")[0] for d in func.decorator_list}
    args = func.args
    positional = list(args.posonlyargs) + list(args.args)
    params: Dict[str, str] = {}
    for arg in positional:
        params[arg.arg] = ast.unparse(arg.annotation) if arg.annotation else ""
    for arg in args.kwonlyargs:
        params[arg.arg] = ast.unparse(arg.annotation) if arg.annotation else ""
    skip_self = in_class and "staticmethod" not in decorators and positional and positional[0].arg in {"self", "cls"}
    if skip_self:
        params.pop(positional[0].arg, None)
    return {"params": params, "vararg": args.vararg is not None, "kwarg": args.kwarg is not None,
            "line": getattr(func, "lineno", 0)}


def annotation_tokens(annotation: str) -> set:
    return set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", annotation.lower()))


def type_compatible(expected: str, annotation: str) -> Optional[bool]:
    if expected in {"any", ""}:
        return True
    if not annotation:
        return None
    tokens = annotation_tokens(annotation)
    if "any" in tokens:
        return True
    if expected == "string":
        return "str" in tokens
    if expected == "integer":
        return "int" in tokens and "bool" not in tokens
    if expected == "number":
        return "int" in tokens or "float" in tokens
    if expected == "boolean":
        return "bool" in tokens
    if expected == "array":
        return bool(tokens & {"list", "sequence", "iterable", "tuple", "set", "frozenset", "array"})
    if expected == "object":
        return bool(tokens - PRIMITIVE_TOKENS)
    return True


_HELPER_CACHE: Dict[Path, Dict[str, Tuple[int, str]]] = {}


def _key_reader_helpers(package_dir: Path) -> Dict[str, Tuple[int, str]]:
    """发现 `def helper(inputs, key): inputs.get(key)` 形式的同包辅助函数。

    这类函数把必填字段读取包装了一层，只扫 `inputs.get` 会漏掉。
    返回 {函数名: (key 参数位置, key 参数名)}。
    """
    if package_dir in _HELPER_CACHE:
        return _HELPER_CACHE[package_dir]
    readers: Dict[str, Tuple[int, str]] = {}
    for path in sorted(package_dir.glob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            params = [a.arg for a in fn.args.args]
            if len(params) < 2 or params[0] != "inputs":
                continue
            for node in ast.walk(fn):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                    continue
                if node.func.attr != "get" or not node.args:
                    continue
                receiver = {n.id for n in ast.walk(node.func.value) if isinstance(n, ast.Name)}
                if params[0] not in receiver:
                    continue
                first = node.args[0]
                if isinstance(first, ast.Name) and first.id in params[1:]:
                    index = params.index(first.id)
                    readers.setdefault(fn.name, (index, first.id))
    _HELPER_CACHE[package_dir] = readers
    return readers


def inputs_field_reads(adapter_path: Path, entry: str) -> Tuple[Optional[Set[str]], Optional[str], bool]:
    """静态收集适配器 run(inputs) 中实际读取的字面量键。

    覆盖三种写法：`inputs.get("x")`、`inputs["x"]`、`require_text(inputs, "x")`
    这类同包辅助函数（键名以字面量出现在调用点）。
    """
    resolved = resolve_module_path(f"{adapter_path}")
    if resolved is None:
        return None, "适配器模块不存在", False
    file_path, chain = resolved
    tree = SourceCache().tree(file_path)
    func, in_class, is_class, error = resolve_attribute(tree, chain, file_path)
    if error or func is None:
        return None, error or "适配器入口不存在", False
    keys: Set[str] = set()
    dynamic = False
    for node in ast.walk(func):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "get" and isinstance(node.func.value, ast.Name) and node.func.value.id == "inputs":
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    keys.add(node.args[0].value)
                else:
                    dynamic = True
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "inputs":
            slc = node.slice
            if isinstance(slc, ast.Constant) and isinstance(slc.value, str):
                keys.add(slc.value)
            else:
                dynamic = True

    helpers = _key_reader_helpers(file_path.parent)
    for node in ast.walk(func):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            callee = node.func.id
        elif isinstance(node.func, ast.Attribute):
            callee = node.func.attr
        else:
            continue
        target = helpers.get(callee)
        if target is None:
            continue
        index, keyword = target
        if not node.args or not isinstance(node.args[0], ast.Name) or node.args[0].id != "inputs":
            continue
        if len(node.args) > index and isinstance(node.args[index], ast.Constant) \
                and isinstance(node.args[index].value, str):
            keys.add(node.args[index].value)
        for kw in node.keywords:
            if kw.arg == keyword and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                keys.add(kw.value.value)
    return keys, None, dynamic


def check_schema(agent_id: str, key: str, schema: Any, report: Report) -> Dict[str, Any]:
    if not isinstance(schema, dict):
        report.error(agent_id, key, "schema 必须是对象")
        return {}
    if schema.get("type") != "object":
        report.error(agent_id, key, "schema.type 必须为 object")
    props = schema.get("properties") or {}
    if not isinstance(props, dict) or not props:
        report.error(agent_id, key, "properties 必须是非空对象")
        return {}
    for name, prop in props.items():
        if not isinstance(prop, dict):
            report.error(agent_id, f"{key}.{name}", "字段声明必须是对象")
            continue
        declared = prop.get("type")
        invalid = [t for t in declared if t not in SCHEMA_TYPES] if isinstance(declared, list) else (
            [] if declared in SCHEMA_TYPES else [declared]
        )
        if invalid:
            report.error(agent_id, f"{key}.{name}.type", f"非法类型 {invalid}")
    required = schema.get("required") or []
    if not isinstance(required, list):
        report.error(agent_id, f"{key}.required", "required 必须是数组")
        required = []
    for name in required:
        if name not in props:
            report.error(agent_id, f"{key}.required", f"`{name}` 在 properties 中不存在")
    return props


def compare_config(agent: Dict[str, Any], cfg: Dict[str, Any], agent_id: str, report: Report) -> None:
    if agent.get("role_id_local") != cfg.get("role_id"):
        report.error(agent_id, "role_id_local", f"与 config.role_id `{cfg.get('role_id')}` 不一致")
    if agent.get("display_name") != cfg.get("display_name"):
        report.error(agent_id, "display_name", "与 config 不一致")
    if agent.get("department") != cfg.get("department"):
        report.error(agent_id, "department", "与 config 不一致")

    actions = (agent.get("permissions") or {}).get("actions") or []
    if cfg.get("action") not in actions:
        report.error(agent_id, "permissions.actions", f"config.action `{cfg.get('action')}` 未出现在注册表权限中")

    budget = agent.get("budget") or {}
    cfg_budget = cfg.get("budget") or {}
    for key in ("max_tokens", "max_calls"):
        if budget.get(key) != cfg_budget.get(key):
            report.error(agent_id, f"budget.{key}", f"注册表 {budget.get(key)!r} ≠ config {cfg_budget.get(key)!r}")

    runtime = agent.get("runtime") or {}
    expect_kind = "deterministic" if cfg.get("kind") == "deterministic" else "model"
    if runtime.get("kind") != expect_kind:
        report.error(agent_id, "runtime.kind", f"应为 {expect_kind}，实际 {runtime.get('kind')!r}")

    adapter = agent.get("adapter") or {}
    cfg_adapter = cfg.get("adapter") or {}
    if adapter.get("module") != cfg_adapter.get("module") or adapter.get("entry") != cfg_adapter.get("entry"):
        report.error(agent_id, "adapter", f"应为 {cfg_adapter}，实际 {adapter}")

    cfg_tools = {t.get("target") for t in (cfg.get("tools") or [])}
    reg_tools = {t.get("path") for t in (agent.get("tools") or [])}
    if cfg_tools != reg_tools:
        missing = sorted(cfg_tools - reg_tools)
        extra = sorted(reg_tools - cfg_tools)
        if missing:
            report.error(agent_id, "tools", f"缺少 config 中的工具：{missing}")
        if extra:
            report.error(agent_id, "tools", f"多出 config 中没有的工具：{extra}")

    # config 显式声明 blocked_tools 时严格比对；完全没这个字段时，注册表的补充记录
    # 不算冲突（config 没有模型化"不可用动作"，不能把"缺字段"读成"断言为空"）。
    if "blocked_tools" in cfg:
        cfg_blocked = {t.get("target") for t in (cfg.get("blocked_tools") or [])}
        reg_blocked = {t.get("tool_id") for t in (agent.get("blocked_tools") or [])}
        if cfg_blocked != reg_blocked:
            report.error(agent_id, "blocked_tools", f"与 config 不一致：config={sorted(cfg_blocked)} registry={sorted(reg_blocked)}")
    elif agent.get("blocked_tools"):
        report.register(agent_id, "blocked_tools",
                        "config 未声明 blocked_tools 字段，注册表补充本角色不可用的动作，并已按 not_implemented / other_process 分类")

    failure = agent.get("failure") or {}
    if failure.get("on_failure") != cfg.get("on_failure"):
        report.error(agent_id, "failure.on_failure", f"注册表 {failure.get('on_failure')!r} ≠ config {cfg.get('on_failure')!r}")
    for key in ("handoff_to", "escalate_to"):
        if failure.get(key) != cfg.get(key):
            report.error(agent_id, f"failure.{key}", f"注册表 {failure.get(key)!r} ≠ config {cfg.get(key)!r}")

    cfg_inputs = cfg.get("inputs") or {}
    cfg_in_names = set(cfg_inputs.get("required") or []) | set(cfg_inputs.get("optional") or [])
    reg_in_names = set(((agent.get("input_schema") or {}).get("properties") or {}).keys())
    if cfg_in_names != reg_in_names:
        report.error(agent_id, "input_schema", f"字段集合与 config 不一致：config={sorted(cfg_in_names)} registry={sorted(reg_in_names)}")
    if set(cfg_inputs.get("required") or []) != set((agent.get("input_schema") or {}).get("required") or []):
        report.error(agent_id, "input_schema.required", "必填集合与 config 不一致")

    cfg_out = set(cfg.get("outputs") or [])
    reg_out = set(((agent.get("output_schema") or {}).get("properties") or {}).keys())
    if cfg_out != reg_out:
        report.error(agent_id, "output_schema", f"输出集合与 config 不一致：config={sorted(cfg_out)} registry={sorted(reg_out)}")


WORKFLOW_ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
WORKFLOW_ENV = "NUTRIPRO_WORKFLOWS_ENABLED"
WORKFLOW_ADMIN_ENV = "NUTRIPRO_WORKFLOW_ADMIN_ACTORS"
WORKFLOW_SCOPES = {"admin", "user"}
PLANNER_KINDS = {"deterministic_template"}


def _module_function_exists(module: str, names: List[str]) -> Optional[str]:
    """确认模块可解析且其中确实定义了给定的顶层函数。"""
    resolved = resolve_module_path(module)
    if resolved is None:
        return f"模块不存在：{module}"
    tree = SourceCache().tree(resolved[0])
    defined = {
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    missing = [name for name in names if name not in defined]
    if missing:
        return f"{module} 中缺少函数：{missing}"
    return None


def validate_workflows(data: Dict[str, Any], ids: List[str], report: Report) -> Dict[str, int]:
    """校验工作流层级：步骤角色、门禁、入口能力、默认关闭状态。"""
    stats = {"workflows": 0, "disabled": 0}
    block = data.get("workflows")
    if not isinstance(block, dict):
        report.error("registry", "workflows", "注册表缺少 workflows 层级，工作流未登记")
        return stats

    vocabulary = block.get("entry_capabilities")
    if not isinstance(vocabulary, dict):
        report.error("registry", "workflows.entry_capabilities", "必须是对象")
        vocabulary = {}
    read_only = set(vocabulary.get("read_only") or [])
    if not read_only:
        report.error("registry", "workflows.entry_capabilities.read_only", "必须声明入口只读动作集合")
    allowed_by_scope = {scope: set(vocabulary.get(scope) or []) for scope in WORKFLOW_SCOPES}
    for scope in sorted(WORKFLOW_SCOPES):
        if not allowed_by_scope[scope]:
            report.error("registry", f"workflows.entry_capabilities.{scope}", f"必须声明 {scope} 入口允许的动作")
        if scope == "user" and not allowed_by_scope[scope] <= read_only:
            report.error("registry", "workflows.entry_capabilities.user",
                         "用户入口只允许只读动作（describe/list/status）")

    items = block.get("items")
    if not isinstance(items, list) or not items:
        report.error("registry", "workflows.items", "必须是非空数组，至少登记一条工作流")
        return stats

    seen: Set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            report.error("registry", "workflows.items[]", "每条工作流必须是对象")
            continue
        wf = str(item.get("workflow_id") or "<missing>")
        if not WORKFLOW_ID_RE.match(wf):
            report.error(wf, "workflow_id", "必须是小写 snake_case")
        if wf in seen:
            report.error(wf, "workflow_id", "workflow_id 重复")
        seen.add(wf)
        stats["workflows"] += 1

        # ---- 步骤与角色绑定 ----
        steps = item.get("steps")
        if not isinstance(steps, list) or not steps:
            report.error(wf, "steps", "必须是非空数组")
            steps = []
        step_ids: List[str] = []
        role_ids: List[str] = []
        gate_flags: Dict[str, bool] = {}
        required_flags: Dict[str, bool] = {}
        for step in steps:
            if not isinstance(step, dict):
                report.error(wf, "steps[]", "步骤必须是对象")
                continue
            sid = str(step.get("step_id") or "<missing>")
            if sid in step_ids:
                report.error(wf, f"steps.{sid}", "step_id 重复")
            prior = set(step_ids)
            depends_on = step.get("depends_on") or []
            if not isinstance(depends_on, list):
                report.error(wf, f"steps.{sid}.depends_on", "必须是数组")
            else:
                for dep in depends_on:
                    if dep not in prior:
                        report.error(wf, f"steps.{sid}.depends_on",
                                     f"依赖 `{dep}` 不在前序步骤中（步骤必须按依赖顺序声明）")
            role_id = str(step.get("role_id") or "<missing>")
            if role_id not in ids:
                report.error(wf, f"steps.{sid}.role_id", f"角色 `{role_id}` 未在 agents 注册")
            step_ids.append(sid)
            role_ids.append(role_id)
            gate_flags[sid] = bool(step.get("gate"))
            required_flags[sid] = bool(step.get("required"))

        # ---- 门禁步骤不可缺 ----
        gate_steps = item.get("gate_steps")
        if not isinstance(gate_steps, list) or not gate_steps:
            report.error(wf, "gate_steps", "门禁步骤不可缺：必须至少声明一个门禁步骤")
            gate_steps = []
        gate_outputs = item.get("gate_outputs") or {}
        for sid in gate_steps:
            if sid not in step_ids:
                report.error(wf, f"gate_steps.{sid}", "门禁步骤不在 steps 中")
                continue
            if not gate_flags.get(sid):
                report.error(wf, f"steps.{sid}.gate", "声明为门禁步骤，但步骤未标 gate=true")
            if not required_flags.get(sid):
                report.error(wf, f"steps.{sid}.required", "门禁步骤必须是必需步骤")
            if not str(gate_outputs.get(sid) or "").strip():
                report.error(wf, f"gate_outputs.{sid}", "门禁步骤必须声明产出物（如 review_report）")
        for sid in gate_outputs:
            if sid not in gate_steps:
                report.error(wf, f"gate_outputs.{sid}", "产出物声明在非门禁步骤上")

        # ---- 修订与上限 ----
        revision_steps = item.get("revision_steps")
        if not isinstance(revision_steps, list) or not revision_steps:
            report.error(wf, "revision_steps", "必须声明可修订步骤")
        else:
            for sid in revision_steps:
                if sid not in step_ids:
                    report.error(wf, f"revision_steps.{sid}", "不在 steps 中")
        if not isinstance(item.get("max_revision"), int) or item.get("max_revision") < 0:
            report.error(wf, "max_revision", "必须是非负整数")
        limits = item.get("limits") or {}
        for key in ("max_tokens", "max_calls"):
            if not isinstance(limits.get(key), int) or limits.get(key) <= 0:
                report.error(wf, f"limits.{key}", f"必须是正整数，当前 {limits.get(key)!r}")

        # ---- catalog_alias 与 feature_roles 一致 ----
        alias = item.get("catalog_alias")
        feature_roles = data.get("feature_roles") or {}
        if alias not in feature_roles:
            report.error(wf, "catalog_alias", f"`{alias}` 不在 feature_roles 中")
        elif set(feature_roles.get(alias) or []) != set(role_ids):
            report.error(wf, "catalog_alias",
                         f"feature_roles.{alias} 与 steps 的角色集合不一致："
                         f"{sorted(feature_roles.get(alias) or [])} ≠ {sorted(role_ids)}")

        # ---- 入口能力不越界 ----
        scopes = item.get("entry_scopes")
        if not isinstance(scopes, dict) or not scopes:
            report.error(wf, "entry_scopes", "必须声明入口能力范围")
            scopes = {}
        for scope, actions in scopes.items():
            if scope not in WORKFLOW_SCOPES:
                report.error(wf, f"entry_scopes.{scope}", "只允许 admin / user 两个入口")
                continue
            if not isinstance(actions, list) or not actions:
                report.error(wf, f"entry_scopes.{scope}", "必须是非空动作数组")
                continue
            unknown = [a for a in actions if a not in allowed_by_scope.get(scope, set())]
            if unknown:
                report.error(wf, f"entry_scopes.{scope}", f"动作 {unknown} 不在该入口允许词表内")
            if scope == "user":
                over = [a for a in actions if a not in read_only]
                if over:
                    report.error(wf, "entry_scopes.user", f"用户入口只读，不能声明 {over}")

        # ---- 默认关闭 ----
        enabled = item.get("enabled") or {}
        if enabled.get("env") != WORKFLOW_ENV:
            report.error(wf, "enabled.env", f"启用开关必须是 {WORKFLOW_ENV}")
        if enabled.get("default_state") != "disabled":
            report.error(wf, "enabled.default_state",
                         f"默认 state 必须是 disabled，当前 {enabled.get('default_state')!r}")
        else:
            stats["disabled"] += 1
        current = enabled.get("currently_enabled")
        if not isinstance(current, list) or current:
            report.error(wf, "enabled.currently_enabled",
                         "注册表不得声明已开启的工作流；开启只来自环境变量")
        if item.get("entry_admin_env") != WORKFLOW_ADMIN_ENV:
            report.error(wf, "entry_admin_env", f"管理员入口身份必须来自 {WORKFLOW_ADMIN_ENV}")

        # ---- 定义来源可解析 ----
        source = item.get("definition_source") or {}
        module = str(source.get("module") or "")
        if not module:
            report.error(wf, "definition_source.module", "必须声明工作流定义所在模块")
        else:
            names = [n for n in (source.get("symbol"), source.get("factory")) if n]
            if not names:
                report.error(wf, "definition_source", "必须声明 symbol 或 factory")
            else:
                problem = _module_function_exists(module, names)
                if problem:
                    report.error(wf, "definition_source", problem)

        # ---- planner 边界：模板 planner 不得写成自主规划 ----
        planner = item.get("planner") or {}
        if planner.get("kind") not in PLANNER_KINDS:
            report.error(wf, "planner.kind",
                         f"只能是 {sorted(PLANNER_KINDS)}，不得把模板 planner 写成模型自主规划")
        replacement = str(planner.get("replacement_point") or "")
        if not replacement.strip():
            report.error(wf, "planner.replacement_point", "必须写明 planner 的替换点")
        if len(str(planner.get("invariants") or "").strip()) < 10:
            report.error(wf, "planner.invariants", "必须写明更换 planner 时不变的边界（校验器/执行器/存储）")
        planner_module = str(planner.get("module") or "")
        if not planner_module:
            report.error(wf, "planner.module", "必须声明 planner 所在模块")
        elif replacement:
            problem = _module_function_exists(planner_module, [replacement])
            if problem:
                report.error(wf, "planner.replacement_point", problem)

        record = item.get("implementation_record")
        if record:
            if not (PROJECT_ROOT / str(record)).is_file():
                report.error(wf, "implementation_record", f"文件不存在：{record}")
    return stats


_WRITE_EFFECTS = {"artifact", "publication"}


def _check_write_effect(agent_id: str, tool: Dict[str, Any], status: str,
                        agent: Dict[str, Any], report: Report) -> None:
    """判定 WRITE 的真实影响：产物落盘还是业务发布。

    既不机械要求每次内部文件写都人工批准，也不把警告直接关掉：

    - ``artifact``（产物落盘）：要有落点证据，登记为已解释差异；
    - ``publication``（业务发布）：必须声明 ``human_gate.required=true``；
    - 未声明：保留原警告，要求作者明确性质；
    - 非法值或两处声明冲突：直接报错。
    """

    tool_id = str(tool.get("tool_id") or "<missing>")
    field = f"tools.{tool_id}.effect"
    gate = agent.get("human_gate") or {}
    declared = gate.get("write_effect")
    effect = tool.get("effect") or declared

    if effect is None:
        if status == "built" and not gate.get("required"):
            report.warn(agent_id, f"tools.{tool_id}.access",
                        "WRITE 工具未声明 human_gate，确认是否真的由角色直接写")
        return

    if effect not in _WRITE_EFFECTS:
        report.error(agent_id, field, f"必须是 {sorted(_WRITE_EFFECTS)} 之一")
        return
    if declared is not None and declared != effect:
        report.error(agent_id, field, "工具 effect 与 human_gate.write_effect 不一致")
        return

    if effect == "publication":
        if not gate.get("required"):
            report.error(agent_id, field,
                         "WRITE 性质为业务发布，必须声明 human_gate.required=true")
        else:
            report.register(agent_id, field, "业务发布由人工闸门执行")
        return

    evidence = str(tool.get("effect_evidence") or "").strip()
    if not evidence:
        report.error(agent_id, f"tools.{tool_id}.effect_evidence",
                     "artifact 写入必须写出落点证据")
        return
    suffix = "，并已声明人工闸门" if gate.get("required") else ""
    report.register(agent_id, field, f"产物落盘（非业务发布）{suffix}：{evidence}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="校验 Agent 规格注册表")
    parser.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    args = parser.parse_args(argv)

    registry_path = Path(args.registry).resolve()
    report = Report()
    matrix = load_access_actions(DOC_203, report)

    if not registry_path.is_file():
        print(f"注册表不存在：{registry_path}")
        return 2
    try:
        data = json.loads(registry_path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        print(f"注册表不是合法 JSON：{exc}")
        return 2

    declared_matrix = set(data.get("access_matrix") or [])
    if matrix and declared_matrix != matrix:
        report.error("registry", "access_matrix", f"与 docs/203 不一致：声明 {sorted(declared_matrix)} / 文档 {sorted(matrix)}")

    agents = data.get("agents")
    if not isinstance(agents, list) or not agents:
        print("注册表缺少 agents 数组")
        return 2

    ids = [a.get("agent_id") for a in agents if isinstance(a, dict)]
    for dup in {i for i in ids if ids.count(i) > 1}:
        report.error(str(dup), "agent_id", "agent_id 重复")

    deterministic_ids = set((data.get("deterministic_roles") or {}).get("qualified_ids") or [])
    conflicts = data.get("name_conflicts") or []
    conflict_by_role = {c.get("role_name"): c for c in conflicts}
    role_aliases = data.get("role_aliases") or {}
    for alias, target in role_aliases.items():
        if target not in ids:
            report.error("registry", f"role_aliases.{alias}", f"别名指向未注册 Agent `{target}`")

    # 同名基名必须显式声明
    base_counts: Dict[str, List[str]] = {}
    for aid in ids:
        if isinstance(aid, str):
            base_counts.setdefault(aid.split(".")[-1], []).append(aid)
    declared_conflict_names = {c.get("role_name") for c in conflicts}
    for base, members in base_counts.items():
        if len(members) > 1 and base not in declared_conflict_names:
            report.error("registry", "name_conflicts", f"基名 `{base}` 有多个条目 {members}，但未在 name_conflicts 中声明")
    for conflict in conflicts:
        qualified = conflict.get("qualified_ids") or []
        for aid in qualified:
            if aid not in ids:
                report.error("registry", f"name_conflicts.{conflict.get('role_name')}", f"声明的 `{aid}` 不存在")
        for wf, target in (conflict.get("bindings") or {}).items():
            if target not in qualified:
                report.error("registry", f"name_conflicts.{conflict.get('role_name')}", f"工作流 `{wf}` 绑定到未声明的 `{target}`")

    stats = {"agents": len([a for a in agents if isinstance(a, dict)]), "tools": 0, "tools_resolved": 0,
             "blocked": 0, "built": 0, "partial": 0, "not_built": 0, "coordinator": 0,
             "deterministic": 0, "aligned": 0}

    for agent in agents:
        if not isinstance(agent, dict):
            report.error("registry", "agents[]", "每个 agent 必须是对象")
            continue
        agent_id = str(agent.get("agent_id") or "<missing>")
        if not AGENT_ID_RE.match(agent_id):
            report.error(agent_id, "agent_id", "必须是小写 snake_case，允许一个 `组.角色` 限定段")

        status = agent.get("implementation_status")
        if status not in IMPLEMENTATION_STATUSES:
            report.error(agent_id, "implementation_status", f"必须是 {sorted(IMPLEMENTATION_STATUSES)} 之一")
        if status == "built":
            stats["built"] += 1
        elif status == "partial":
            stats["partial"] += 1
        elif status == "not_built":
            stats["not_built"] += 1
        else:
            stats["coordinator"] += 1

        for required_key in ("display_name", "layer", "responsibility", "can", "cannot", "input_schema",
                             "output_schema", "adapter_binding", "tools", "permissions", "budget", "failure", "runtime"):
            if required_key not in agent:
                report.error(agent_id, required_key, "缺少必填字段")
        if len(str(agent.get("responsibility") or "")) < 15:
            report.error(agent_id, "responsibility", "职责必须写清能做什么与不能做什么")
        for key in ("can", "cannot"):
            if not isinstance(agent.get(key), list) or not agent.get(key):
                report.error(agent_id, key, "必须是非空数组")

        runtime = agent.get("runtime") or {}
        if runtime.get("kind") not in RUNTIME_KINDS:
            report.error(agent_id, "runtime.kind", f"必须是 {sorted(RUNTIME_KINDS)} 之一")
        if runtime.get("kind") == "deterministic":
            stats["deterministic"] += 1
            if runtime.get("model_calls") != 0:
                report.error(agent_id, "runtime.model_calls", "确定性程序角色必须声明 model_calls=0")
            if agent_id not in deterministic_ids:
                report.error(agent_id, "deterministic_roles", "确定性角色未列入 deterministic_roles.qualified_ids")

        # ---- 工具路径 ----
        tool_index: Dict[str, Dict[str, Any]] = {}
        tools = agent.get("tools") or []
        if not isinstance(tools, list):
            report.error(agent_id, "tools", "必须是数组")
            tools = []
        for tool in tools:
            if not isinstance(tool, dict):
                report.error(agent_id, "tools[]", "工具项必须是对象")
                continue
            tool_id = str(tool.get("tool_id") or "<missing>")
            if tool_id in tool_index:
                report.error(agent_id, f"tools.{tool_id}", "同一 Agent 内 tool_id 重复")
            tool_index[tool_id] = tool
            stats["tools"] += 1
            path = str(tool.get("path") or "")
            if tool.get("access") not in matrix:
                report.error(agent_id, f"tools.{tool_id}.access", f"权限动作 `{tool.get('access')}` 不在 docs/203 矩阵内")
            if tool.get("access") == "WRITE":
                _check_write_effect(agent_id, tool, status, agent, report)
            resolved = resolve_module_path(path)
            if resolved is None:
                report.error(agent_id, f"tools.{tool_id}.path", f"模块不存在：{path}")
                continue
            file_path, chain = resolved
            node, in_class, is_class, error = resolve_attribute(SourceCache().tree(file_path), chain, file_path)
            if error:
                report.error(agent_id, f"tools.{tool_id}.path", f"{error}：{path}")
                continue
            stats["tools_resolved"] += 1
            tool["_signature"] = None if is_class else extract_signature(node, in_class)
            tool["_is_class"] = is_class

        # ---- 输入输出 ----
        check_schema(agent_id, "input_schema", agent.get("input_schema"), report)
        check_schema(agent_id, "output_schema", agent.get("output_schema"), report)

        # ---- 适配器 ----
        binding = agent.get("adapter_binding") or {}
        adapter_entry = binding.get("adapter_entry")
        if adapter_entry:
            resolved = resolve_module_path(str(adapter_entry))
            if resolved is None:
                report.error(agent_id, "adapter_binding.adapter_entry", f"适配器模块不存在：{adapter_entry}")
            else:
                node, in_class, is_class, error = resolve_attribute(
                    SourceCache().tree(resolved[0]), resolved[1], resolved[0]
                )
                if error:
                    report.error(agent_id, "adapter_binding.adapter_entry", error)
                else:
                    signature = extract_signature(node, in_class)
                    for param, expected in (binding.get("accepts") or {}).items():
                        if param not in signature["params"] and not signature["kwarg"]:
                            report.error(agent_id, f"adapter_binding.accepts.{param}", f"适配器签名里没有参数 `{param}`")
                            continue
                        verdict = type_compatible(str(expected), signature["params"].get(param, ""))
                        if verdict is False:
                            report.error(agent_id, f"adapter_binding.accepts.{param}",
                                         f"声明 {expected} 与注解 `{signature['params'].get(param)}` 不一致")
                    reads, read_error, dynamic = inputs_field_reads(str(adapter_entry), "")
                    if read_error:
                        report.error(agent_id, "adapter_binding.adapter_entry", read_error)
                    elif reads is not None:
                        declared = set(((agent.get("input_schema") or {}).get("properties") or {}).keys())
                        required = set((agent.get("input_schema") or {}).get("required") or [])
                        gaps = {
                            g.get("field"): g
                            for g in (agent.get("known_config_gaps") or [])
                            if isinstance(g, dict) and g.get("kind", "required_not_read") == "required_not_read"
                        }
                        only_adapter = {
                            g.get("field"): g
                            for g in (agent.get("adapter_only_inputs") or [])
                            if isinstance(g, dict) and g.get("field")
                        }
                        for name in sorted(required - reads):
                            if name in gaps:
                                report.register(agent_id, f"known_config_gaps.{name}",
                                                str(gaps[name].get("detail") or "已登记必填字段与适配器读取不一致"))
                            else:
                                report.error(agent_id, f"input_schema.{name}",
                                             "必填字段在适配器中没有任何字面量读取（inputs.get/inputs[...]）")
                        for name in sorted(reads - declared):
                            if name in only_adapter:
                                report.register(agent_id, f"adapter_only_inputs.{name}",
                                                str(only_adapter[name].get("detail") or "适配器读取的未声明字段（已登记）"))
                            else:
                                report.warn(agent_id, f"input_schema.{name}", "适配器读取了未声明的输入字段")
                        if dynamic:
                            report.warn(agent_id, "adapter_binding", "适配器存在动态键读取，静态比对不完整")
        else:
            bound = tool_index.get(binding.get("tool_id"))
            if bound is None:
                report.error(agent_id, "adapter_binding.tool_id", f"`{binding.get('tool_id')}` 不在本 Agent 的 tools 中")
            elif bound.get("_signature"):
                params = bound["_signature"]["params"]
                for param, expected in (binding.get("accepts") or {}).items():
                    if param not in params:
                        report.error(agent_id, f"adapter_binding.accepts.{param}", f"签名里没有参数 `{param}`")
                        continue
                    if type_compatible(str(expected), params.get(param, "")) is False:
                        report.error(agent_id, f"adapter_binding.accepts.{param}",
                                     f"声明 {expected} 与注解 `{params.get(param)}` 不一致")

        # ---- 权限 / 预算 / 失败 ----
        actions = (agent.get("permissions") or {}).get("actions")
        if not isinstance(actions, list) or not actions:
            report.error(agent_id, "permissions.actions", "必须是非空数组")
        else:
            for action in actions:
                if action not in matrix:
                    report.error(agent_id, "permissions.actions", f"权限动作 `{action}` 不在 docs/203 矩阵内")

        budget = agent.get("budget") or {}
        if not str(budget.get("profile") or "").strip() or not str(budget.get("basis") or "").strip():
            report.error(agent_id, "budget", "profile 与 basis 不能为空")
        for key in ("max_tokens", "max_calls"):
            if not isinstance(budget.get(key), int) or budget.get(key) <= 0:
                report.error(agent_id, f"budget.{key}", f"必须是正整数，当前 {budget.get(key)!r}")

        failure = agent.get("failure") or {}
        if failure.get("on_failure") not in FAILURE_ACTIONS:
            report.error(agent_id, "failure.on_failure", f"必须是 {sorted(FAILURE_ACTIONS)} 之一")
        if "on_tool_failure" in failure:
            report.error(agent_id, "failure.on_tool_failure", "schema 2.0 已改用 on_failure，旧字段会让实现方读到两套定义")
        if not isinstance(failure.get("retry"), int) or failure.get("retry") < 0:
            report.error(agent_id, "failure.retry", "必须是非负整数")
        for key in ("handoff_to", "escalate_to"):
            target = failure.get(key)
            if target is None:
                continue
            if target in ids or target in {"user", "human"}:
                continue
            if role_aliases.get(target) in ids:
                continue
            report.error(agent_id, f"failure.{key}",
                         f"目标 `{target}` 不是已注册 Agent（如为旧角色名，请在 role_aliases 中登记）")
        if not str(failure.get("notes") or "").strip():
            report.error(agent_id, "failure.notes", "必须写清失败后的处理方式")

        # ---- 工作流绑定 ----
        # 只有同名冲突里的角色才受该冲突的绑定约束；同组的其它角色（如 W3 链上的
        # writing/verification）也声明 W3 是正常的，不构成冲突。
        conflict = conflict_by_role.get(agent_id.split(".")[-1])
        if conflict:
            for wf in agent.get("workflow_bindings") or []:
                target = (conflict.get("bindings") or {}).get(wf)
                if target and target != agent_id:
                    report.error(agent_id, f"workflow_bindings.{wf}",
                                 f"同名裁定要求绑定 `{target}`，此处为 `{agent_id}`")

        # ---- blocked_tools ----
        for item in agent.get("blocked_tools") or []:
            if not isinstance(item, dict):
                report.error(agent_id, "blocked_tools[]", "必须是对象")
                continue
            tid = item.get("tool_id") or "<?>"
            text = str(item.get("reason") or item.get("missing") or "").strip()
            if len(text) < 4:
                report.error(agent_id, f"blocked_tools.{tid}", "必须写清缺什么，不能用空泛描述")
            stats["blocked"] += 1

        # ---- 与各组 config 双向比对 ----
        source_config = agent.get("source_config")
        if status in {"built", "partial"}:
            if not source_config:
                report.error(agent_id, "source_config", "已落地/部分建成角色必须给出来源 config 路径")
            else:
                cfg_path = PROJECT_ROOT / source_config
                if not cfg_path.is_file():
                    report.error(agent_id, "source_config", f"文件不存在：{source_config}")
                else:
                    try:
                        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                    except json.JSONDecodeError as exc:
                        report.error(agent_id, "source_config", f"config 不是合法 JSON：{exc}")
                    else:
                        before = len(report.errors)
                        compare_config(agent, cfg, agent_id, report)
                        if len(report.errors) == before:
                            stats["aligned"] += 1
        elif source_config:
            report.warn(agent_id, "source_config", f"未落地角色声明了 config 路径：{source_config}")

    for feature, roles in (data.get("feature_roles") or {}).items():
        for role in roles or []:
            if role not in ids:
                report.error("registry", f"feature_roles.{feature}", f"引用了未注册的 agent `{role}`")
    for aid in data.get("unbuilt_roles") or []:
        if aid not in ids:
            report.error("registry", "unbuilt_roles", f"`{aid}` 未注册")

    workflow_stats = validate_workflows(data, ids, report)

    print("=" * 72)
    print("Agent 规格注册表静态校验（schema 2.0 / 与四组 config 对齐）")
    print(f"注册表：{registry_path}")
    print(f"权限矩阵：{DOC_203.relative_to(PROJECT_ROOT)} -> {sorted(matrix)}")
    print("=" * 72)
    print(f"Agent 总数：{stats['agents']}（协调层 {stats['coordinator']} / 已落地 {stats['built']} / 部分建成 {stats['partial']} / 未落地 {stats['not_built']}）")
    print(f"确定性程序角色：{stats['deterministic']}")
    print(f"工具条目：{stats['tools']}，可解析：{stats['tools_resolved']}，不可解析：{stats['tools'] - stats['tools_resolved']}")
    print(f"与 config 完全一致的已落地角色：{stats['aligned']}/{stats['built'] + stats['partial']}")
    print(f"blocked_tools：{stats['blocked']} 条")
    print(f"工作流：{workflow_stats['workflows']} 条（默认关闭 {workflow_stats['disabled']}）")
    report.dump()
    print("\n" + ("通过：0 个错误。" if not report.errors else f"未通过：{len(report.errors)} 个错误。"))
    if report.warnings:
        print(f"另有 {len(report.warnings)} 个警告（不阻断）。")
    if report.registered:
        print(f"另有 {len(report.registered)} 条已在注册表显式登记的差异（不重复告警）。")
    return 1 if report.errors else 0


if __name__ == "__main__":
    sys.exit(main())
