"""pytest 全局 fixtures"""
import sys
import os
import pytest

# 将 ai_service 目录加入 sys.path，使测试可直接 import 模块
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


@pytest.fixture
def scorer():
    """质量打分器实例"""
    from utils.quality_scorer import QualityScorer
    return QualityScorer()


@pytest.fixture
def fallback_engine():
    """本地兜底引擎实例"""
    from local_fallback_engine import fallback_engine
    return fallback_engine


# ----------------------------------------------------------------------
# 单例影子属性自动清理（防"遮蔽性地雷"）
# ----------------------------------------------------------------------
# 背景（2026-10-17 踩坑实录）：``monkeypatch.setattr(模块单例, "process", fake)``
# 撤消时，monkeypatch 用 getattr 取到的**绑定方法**写回实例 __dict__ ——
# 于是单例身上永久多出一个 process 实例属性。此后任何人再打
# ``AgentOrchestrator.process``（类级 patch）都会被这个实例属性遮蔽，
# 悄悄失效：真实方法被调用，测试以毫无关系的错误失败（"Unknown agent: weekly"）。
# 三个测试文件（dispatcher/memory/voice_hint）都踩过，且只在**全量跑**时
# 才暴露（单文件跑永远是绿的）——最难发现的一类测试污染。
#
# 本夹具在每个用例结束后，把"类上本来就有、却被误写进实例 __dict__"的
# 方法名影子删掉，恢复"方法只在类上"的正常状态。实例状态字段
# （_store/_mode_router/_registry 等，__init__ 合法设置的）不受影响。
_ORCH_METHOD_SHADOWS = (
    "process", "chat", "_try_capability", "_stage_conversation",
    "extract_memory", "_extract_router_kwargs", "_publish_guard_trace",
    "chat_stream_setup", "finalize_chat_stream",
)


# ----------------------------------------------------------------------
# 单测禁用「护栏语义复核」的真实大模型调用（防挂死）
# ----------------------------------------------------------------------
# 背景（2026-10-18 实测）：`.env` 里 ``GUARD_SEMANTIC_REVIEW_ENABLED=true`` +
# ``GUARD_SEMANTIC_MODE=cloud``，于是任何走到护栏的用例都会**串行发真实云端
# LLM 请求**（默认 3 票 × 10s 超时 × 重试）。在无预算上下文（单测没有请求
# deadline）时 timeout 不被链路预算钳制，一个用例能把整套单测拖到几分钟以上：
# 实测 ``test_flywheel.py::test_recall_returns_most_similar_first`` 卡在
# ``ssl.read`` 上，全量 ``tests/unit`` 跑 9 分钟仍无结果。
#
# 这不只是慢：它让"单元测试"依赖外网与密钥，CI 上会变成"网络好就过、
# 网络差就挂"，回归保护等于没有（与 test_flywheel.py 开头声明的原则冲突）。
#
# 处理方式：只在**全局单例**上把开关置为 False。需要验证语义复核行为的用例
# （test_semantic_review.py / test_guard_semantic_check.py）都是自己
# ``SemanticReviewer(caller=桩, enabled=True)`` 或 monkeypatch 模块属性，
# 不受本夹具影响。
@pytest.fixture(autouse=True)
def _disable_guard_semantic_llm():
    """单测期间关闭护栏语义复核的真实 LLM 调用（用例结束原样恢复）。"""
    try:
        from guardrails.semantic_review import semantic_reviewer
    except Exception:  # noqa: BLE001 模块缺失不应影响用例
        yield
        return
    prev = getattr(semantic_reviewer, "_explicit_enabled", None)
    semantic_reviewer._explicit_enabled = False
    try:
        yield
    finally:
        semantic_reviewer._explicit_enabled = prev


@pytest.fixture(autouse=True)
def _unshadow_orchestrator_methods():
    """用例结束后清掉 orchestrator 单例上的方法影子（见上方说明）。"""
    yield
    try:
        from agent.orchestrator import orchestrator
        for name in _ORCH_METHOD_SHADOWS:
            # 只删"类上也有"的影子；类上没有的名字说明是别的机制设的，不碰
            if name in orchestrator.__dict__ and hasattr(type(orchestrator), name):
                del orchestrator.__dict__[name]
    except Exception:  # noqa: BLE001 清理失败绝不能拖垮用例本身
        pass
