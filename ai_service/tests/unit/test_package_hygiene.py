"""包级命名卫生回归测试（B6）。

背景：agent/__init__.py 曾写 `nlu_parser = NLUParser()`，把子模块属性
agent.nlu_parser 覆盖成实例——`from agent import nlu_parser` 拿到实例而非模块，
项目真实踩过（要用模块函数只能 importlib 绕开）。此测试锁死该纪律。
"""

import types


def test_agent_nlu_parser_is_module_not_instance():
    import agent

    assert isinstance(agent.nlu_parser, types.ModuleType), (
        "agent.nlu_parser 又被绑成实例了——请删 agent/__init__.py 里的同名实例，"
        "实例统一从 agent.nlu_parser import agent 获取"
    )


def test_nlu_instance_importable_from_submodule():
    from agent.nlu_parser import agent as nlu_instance

    assert hasattr(nlu_instance, "parse")
    assert hasattr(nlu_instance, "parse_meal")
