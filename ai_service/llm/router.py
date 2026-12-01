"""LLM 路由模块

原有代码保留所有功能，新增：
1. LLM 异常分类（超时/密钥失效/限流/未知）
2. chat() 增加 timeout 参数 + 递增间隔重试
3. Token 用量记录
4. 支持 Ollama 本地后端（通过 LLM_MODE=local 切换）
"""

import json
import re
import os
import time
import logging
from typing import Optional
import httpx
import requests
from openai import OpenAI
from config.settings import settings
from utils.network import local_direct_proxies

# 运行时预算：本模块是所有模型调用的**唯一咽喉**，
# 在这里钳制超时即覆盖 mode_router / routers/chat.py 的全部调用路径。
from runtime.deadline import clamp_timeout, deadline_expired
# 出站预算绑定：每次真实 HTTP 尝试挂在当前步骤的任务/链路/角色上（见 budget_context 说明）。
from llm.budget_context import current_scope, estimate_prompt_tokens

logger = logging.getLogger(__name__)


# ============================================================
# LLM 异常分类
# ============================================================

class LLMTimeoutError(Exception):
    """LLM 请求超时"""
    pass

class LLMAuthError(Exception):
    """API 密钥失效"""
    pass

class LLMRateLimitError(Exception):
    """请求频率限制"""
    pass

class LLMUnknownError(Exception):
    """其他 LLM 异常"""
    pass


# ============================================================
# Token 用量追踪
# ============================================================

class TokenTracker:
    """Token 用量追踪——记录每日消耗与缓存命中，超限自动切换"""

    def __init__(self, db_path: str = None):
        self._db_path = db_path or settings.TOKEN_USAGE_DB
        # 惰性加载（2026-10-16）：原实现 import 即 _init_db() + _load_today()，
        # 任何 `import llm.router`（几乎被全链路链式导入）都会建 token_usage 表并读库。
        # 改为首次使用时再建表/读今日计数，消除 import 期磁盘 I/O。
        self._loaded = False
        self._daily_total = 0
        self._daily_cached = 0
        # 请求级 LLM 调用明细（区分本地/云端）：由 success_response 统一附加到响应 data.tokens，
        # 读取即清空，避免串到下一个请求。并发下可能有轻微串扰，演示场景可接受。
        self._pending = {
            "local": {"input": 0, "output": 0, "total": 0, "calls": 0, "model": ""},
            "cloud": {"input": 0, "output": 0, "total": 0, "calls": 0, "cached": 0, "model": ""},
        }

    def _ensure_loaded(self):
        """首次使用才建表 + 读今日计数（幂等；import 期零磁盘 I/O）。"""
        if self._loaded:
            return
        self._init_db()
        self._daily_total = self._load_today()
        self._daily_cached = self._load_today("cached_tokens")
        self._loaded = True

    def _init_db(self):
        from utils.sqlite_utils import init_db
        init_db(
            self._db_path,
            ddl_statements=["""
                CREATE TABLE IF NOT EXISTS token_usage (
                    date TEXT PRIMARY KEY,
                    total_tokens INTEGER DEFAULT 0,
                    cached_tokens INTEGER DEFAULT 0
                )
            """],
            indexes=[],
        )
        # 兼容旧表：早期版本没有 cached_tokens 列，动态补列（幂等）
        try:
            from utils.sqlite_utils import get_conn
            conn = get_conn(self._db_path)
            cursor = conn.cursor()
            cursor.execute(
                "ALTER TABLE token_usage ADD COLUMN cached_tokens INTEGER DEFAULT 0")
            conn.commit()
            conn.close()
        except Exception:
            pass  # 列已存在则忽略

    def _load_today(self, column: str = "total_tokens") -> int:
        from utils.sqlite_utils import get_conn
        today = time.strftime("%Y-%m-%d")
        conn = get_conn(self._db_path)
        cursor = conn.cursor()
        try:
            cursor.execute(
                f"SELECT {column} FROM token_usage WHERE date=?", (today,))
            row = cursor.fetchone()
        finally:
            conn.close()
        return row[0] if row else 0

    def record(self, tokens: int, cached_tokens: int = 0, source: str = "cloud",
               input_tokens: int = 0, output_tokens: int = 0, model: str = ""):
        """记录本次消耗。cached_tokens 为上下文缓存命中的输入 token 数（DeepSeek 自动管理）

        source: local=Ollama本地 / cloud=DeepSeek云端（用于请求级明细区分）
        input_tokens / output_tokens: 本次调用的输入/输出 token 数
        model: 实际使用的模型名（本地/云端各自展示）
        """
        from utils.sqlite_utils import get_conn
        self._ensure_loaded()
        today = time.strftime("%Y-%m-%d")
        self._daily_total += tokens
        self._daily_cached += cached_tokens
        conn = get_conn(self._db_path)
        cursor = conn.cursor()
        cursor.execute(
            "INSERT OR REPLACE INTO token_usage (date, total_tokens, cached_tokens) "
            "VALUES (?, "
            "COALESCE((SELECT total_tokens FROM token_usage WHERE date=?), 0) + ?, "
            "COALESCE((SELECT cached_tokens FROM token_usage WHERE date=?), 0) + ?)",
            (today, today, tokens, today, cached_tokens)
        )
        conn.commit()
        conn.close()

        # 请求级明细（区分本地/云端）
        key = "local" if source == "local" else "cloud"
        entry = self._pending[key]
        entry["input"] += int(input_tokens or 0)
        entry["output"] += int(output_tokens or 0)
        entry["total"] += int(tokens or 0)
        entry["calls"] += 1
        if model:
            entry["model"] = model

        # 同步写进请求 trace（2026-11-14）：
        # trace 早有 local_tokens/cloud_tokens/total_tokens 列，但**没有任何地方写入**，
        # 导致"这一次请求花了多少"根本查不到（只有日汇总）。
        # 这里记录的是上游 usage 返回值，口径 = provider_reported（实测）。
        try:
            from observability.trace import note_llm_usage
            note_llm_usage(source=key, total=tokens,
                           input_tokens=input_tokens, output_tokens=output_tokens,
                           model=model, measured=True)
        except Exception:  # pragma: no cover - 观测不得影响业务
            pass

    def drain_request_tokens(self) -> dict:
        """读取并清空本次请求的 LLM 调用明细（区分本地/云端）。

        success_response 统一调用：无任何 LLM 调用时 total=0，调用方自行决定是否附加。
        """
        data = {
            "local": dict(self._pending["local"]),
            "cloud": dict(self._pending["cloud"]),
            "total": self._pending["local"]["total"] + self._pending["cloud"]["total"],
        }
        for key in ("local", "cloud"):
            entry = self._pending[key]
            for field in ("input", "output", "total", "calls", "cached"):
                if field in entry:
                    entry[field] = 0
            entry["model"] = ""
        return data

    @property
    def is_over_limit(self) -> bool:
        self._ensure_loaded()
        return self._daily_total >= settings.LLM_DAILY_TOKEN_LIMIT

    @property
    def daily_total(self) -> int:
        """今日已记 token（惰性加载，供预算账本与旧日额度对齐口径）。"""
        self._ensure_loaded()
        return int(self._daily_total)

    @property
    def cache_hit_rate(self) -> float:
        """今日缓存命中率：命中缓存 token / 今日总 token（0~1，无消耗为 0）"""
        self._ensure_loaded()
        if self._daily_total <= 0:
            return 0.0
        return round(min(self._daily_cached / self._daily_total, 1.0), 4)

    def log_cache_stats(self):
        """输出今日缓存命中统计（调试观测用，可接日志）"""
        logger.info(
            "TokenTracker 今日 total=%s cached=%s hit_rate=%.2f%%",
            self._daily_total, self._daily_cached, self.cache_hit_rate * 100,
        )


# ============================================================
# LLM 路由主类
# ============================================================

class LLMRouter:

    def __init__(self, client: Optional[OpenAI] = None,
                 token_tracker: Optional[TokenTracker] = None):
        self._client: Optional[OpenAI] = client
        self._token_tracker = token_tracker or TokenTracker()
        self._mode = settings.LLM_MODE  # cloud / local
        self._ollama_available = None   # None=未检测, bool=检测结果
        self._ollama_real_model = settings.OLLAMA_MODEL  # 实际可用模型名

    # ---------------- 出站尝试与账本绑定 ----------------

    @staticmethod
    def _sdk_max_retries() -> int:
        """SDK 内部重试次数（试点默认 0）。

        OpenAI SDK 自带的重试对我们不可见：一次 ``create`` 可能已经向
        上游发了 3 个请求，账本却只能记 1 条。所以试点强制 0，让每一次
        真实 HTTP 尝试都经过本模块的循环与预扣；需要重试时由调用方显式
        传 ``max_retries``，同样是逐次入账。
        """
        raw = os.getenv("LLM_SDK_MAX_RETRIES", "0").strip()
        try:
            return max(0, int(raw))
        except ValueError:
            return 0

    def _begin_attempt(self, messages: list, *, model: str,
                       source: str = "cloud",
                       max_output_tokens: Optional[int] = None):
        """真实发请求前预扣。无任务上下文返回 None（日额度仍由 TokenTracker 兜底）。"""
        scope = current_scope()
        ledger = getattr(scope, "ledger", None) if scope else None
        if ledger is None:
            return None
        tokens = estimate_prompt_tokens(messages) + int(max_output_tokens or 0)
        return ledger.reserve_attempt(
            scope.task_id, run_id=scope.run_id, step_id=scope.step_id,
            tokens=tokens, model=model, source=source,
            chain_id=scope.chain_id, role_id=scope.step_id)

    @staticmethod
    def _usage_numbers(usage, input_attr: str, output_attr: str):
        """返回 (total, input, output)；拿不到 usage 时返回 None（不伪造 0）。"""
        if usage is None:
            return None
        inp = getattr(usage, input_attr, None)
        out = getattr(usage, output_attr, None)
        total = getattr(usage, "total_tokens", None)
        try:
            inp = int(inp) if inp is not None else 0
            out = int(out) if out is not None else 0
            total = int(total) if total is not None else inp + out
        except (TypeError, ValueError):
            return None
        if total <= 0 and inp <= 0 and out <= 0:
            return None
        return max(total, inp + out), inp, out

    def _settle_attempt(self, reservation, usage, *, model: str,
                        input_attr: str = "prompt_tokens",
                        output_attr: str = "completion_tokens",
                        http_status: int = 200,
                        wait_ms: Optional[int] = None) -> None:
        """成功返回后结算。usage 缺失时写 unknown，绝不当成 0。"""
        if reservation is None:
            return
        ledger = getattr(reservation, "ledger", None)
        if ledger is None:
            return
        numbers = self._usage_numbers(usage, input_attr, output_attr)
        if numbers is None:
            ledger.settle_unknown(
                reservation.ledger_id, reason="USAGE_MISSING",
                http_status=http_status, wait_ms=wait_ms)
            return
        total, inp, out = numbers
        ledger.settle_attempt(
            reservation.ledger_id, actual_tokens=total,
            input_tokens=inp, output_tokens=out, model=model,
            http_status=http_status, wait_ms=wait_ms)

    @staticmethod
    def _transport_failure_kind(exc: Exception):
        """区分：客户端超时 / 上游执行未知 / 明确未计费（可退还）。

        返回 (kind, http_status)，kind ∈ {timeout, unknown, released}。
        """
        status = getattr(exc, "status_code", None)
        if status is None:
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", None)
        try:
            import openai as _openai
            if isinstance(exc, getattr(_openai, "APITimeoutError", ())):
                return "timeout", status
            if isinstance(exc, getattr(_openai, "APIConnectionError", ())):
                # 连接中断时无法确认上游是否已开始执行 → 按未知处理，保留预扣
                return "unknown", status
        except Exception:  # pragma: no cover - 异常分类不得影响主流程
            pass
        if isinstance(exc, (httpx.TimeoutException, requests.Timeout)):
            return "timeout", status
        if isinstance(exc, requests.ConnectionError):
            # 本地 Ollama 连接中断：无法确认是否已开始生成 → 未知
            return "unknown", status
        if status is not None:
            try:
                code = int(status)
            except (TypeError, ValueError):
                return "unknown", None
            # 4xx（不含 408/409）是上游明确拒绝，未产生生成费用 → 可退还
            if 400 <= code < 500 and code not in (408, 409):
                return "released", code
            return "unknown", code
        return "unknown", None

    def _note_attempt_failure(self, reservation, exc: Exception, *,
                              model: str = "",
                              wait_ms: Optional[int] = None) -> None:
        """把一次失败的出站尝试写进账本（超时 / 未知 / 退还三种状态分开）。"""
        if reservation is None:
            return
        ledger = getattr(reservation, "ledger", None)
        if ledger is None:
            return
        kind, status = self._transport_failure_kind(exc)
        code = str(getattr(exc, "code", "") or exc.__class__.__name__).upper()
        if kind == "timeout":
            ledger.mark_attempt_timeout(
                reservation.ledger_id, error_code=code, wait_ms=wait_ms)
        elif kind == "released":
            ledger.cancel_reservation(reservation.ledger_id, reason=code)
        else:
            ledger.mark_attempt_unknown(
                reservation.ledger_id, error_code=code, http_status=status,
                wait_ms=wait_ms)

    @property
    def mode(self) -> str:
        return self._mode

    def daily_quota_state(self) -> dict:
        """今日额度实况（旧口径），供预算账本读取。

        为什么不直接读 ``_token_tracker``：多 Agent 底座需要把"旧日额度"和
        "任务账本"放在同一个判定里，二者必须看到同一份数字。这里只暴露只读
        快照，不改变原有 ``is_over_limit`` 的调用点与语义。
        """
        used = self._token_tracker.daily_total
        limit = int(settings.LLM_DAILY_TOKEN_LIMIT)
        return {"used": used, "limit": limit, "over": used >= limit}

    @property
    def client(self) -> OpenAI:
        if self._client is None:
            if not settings.DEEPSEEK_API_KEY:
                raise ValueError("DEEPSEEK_API_KEY is not configured")
            self._client = OpenAI(
                api_key=settings.DEEPSEEK_API_KEY,
                base_url=settings.DEEPSEEK_API_BASE,
                timeout=self._client_timeout(),
                # 试点默认 0：SDK 内部重试不可见，会破坏"逐次尝试入账"。
                max_retries=self._sdk_max_retries(),
            )
        return self._client

    # ---- 超时分层（2026-11-14：让三个"只定义未读取"的配置真正生效）----

    @staticmethod
    def _client_timeout() -> "httpx.Timeout":
        """客户端默认超时：连接/读取分档，供未显式传 timeout 的调用兜底。"""
        return httpx.Timeout(
            float(settings.LLM_READ_TIMEOUT),
            connect=float(settings.LLM_CONNECT_TIMEOUT),
            write=float(settings.LLM_CONNECT_TIMEOUT),
            pool=float(settings.LLM_CONNECT_TIMEOUT),
        )

    @staticmethod
    def _request_timeout(req_timeout: float) -> "httpx.Timeout":
        """单次调用的超时：读取不超过请求预算，连接不超过 LLM_CONNECT_TIMEOUT。

        为什么不能直接传一个数字：OpenAI SDK 会把数字展开成所有阶段同值，
        连接超时也就被抬到请求预算（默认 30s），``LLM_CONNECT_TIMEOUT``
        永远用不上 —— 这正是改造前它"配了但没生效"的原因。
        """
        read = max(0.5, min(float(req_timeout), float(settings.LLM_READ_TIMEOUT)))
        connect = max(0.5, min(float(settings.LLM_CONNECT_TIMEOUT), read))
        return httpx.Timeout(read, connect=connect, write=connect, pool=connect)

    @staticmethod
    def _budget_deadline() -> float:
        """本次调用的墙钟硬截止（``LLM_TOTAL_BUDGET``；<=0 表示不限）。"""
        budget = float(settings.LLM_TOTAL_BUDGET)
        return float("inf") if budget <= 0 else time.monotonic() + budget

    @staticmethod
    def _remaining_budget(deadline: float) -> float:
        return float("inf") if deadline == float("inf") else deadline - time.monotonic()

    def _ollama_check(self) -> bool:
        """检测 Ollama 服务是否可用（结果缓存）

        Ollama 的 /api/tags 返回的模型名通常带 :latest 后缀，
        这里做容错匹配：配置名是无后缀的短名时也能命中。
        """
        if self._ollama_available is not None:
            return self._ollama_available
        try:
            resp = requests.get(
                f"{settings.OLLAMA_BASE_URL}/api/tags", timeout=3)
            if resp.status_code == 200:
                models = [m["name"] for m in resp.json().get("models", [])]
                # 精确匹配 OR 短名前缀匹配（应对 :latest 后缀）
                target = settings.OLLAMA_MODEL
                matched = target in models or any(
                    m.startswith(target + ":") for m in models)
                if matched:
                    # 记录实际可用的完整模型名，供 _ollama_chat 使用
                    self._ollama_real_model = next(
                        (m for m in models if m == target or m.startswith(target + ":")),
                        target)
                    self._ollama_available = True
                    logger.info(f"Ollama 可用，模型: {self._ollama_real_model}")
                else:
                    self._ollama_available = False
                    logger.warning(
                        f"Ollama 运行中但模型 {target} 不存在，"
                        f"可用: {models}")
            else:
                self._ollama_available = False
        except Exception as e:
            self._ollama_available = False
            logger.warning(f"Ollama 不可用: {e}")
        return self._ollama_available

    def _ollama_chat(self, messages: list, timeout: Optional[float] = None) -> str:
        """Ollama 本地对话（保持与云端 chat() 接口一致）"""
        # 模型不可用时给出明确错误，由上层降级处理
        if not self._ollama_check():
            raise LLMUnknownError(
                f"Ollama 服务不可用或模型 {settings.OLLAMA_MODEL} 未加载")

        # 使用实际匹配到的完整模型名（可能带 :latest 后缀）
        real_model = getattr(self, "_ollama_real_model", settings.OLLAMA_MODEL)
        # 本地模型名义超时是 OLLAMA_TIMEOUT（默认 300s，为观察真实耗时而设），
        # 但它在「端到端预算」下会被钳到剩余时间 —— 否则云端超时后再等 5 分钟，
        # 用户早已放弃。无预算上下文时 clamp_timeout 原样返回，行为不变。
        effective_timeout = clamp_timeout(
            "local", timeout if timeout is not None else settings.OLLAMA_TIMEOUT)
        options = {
            "temperature": settings.OLLAMA_TEMPERATURE,
            "num_ctx": settings.OLLAMA_NUM_CTX,
        }
        if settings.OLLAMA_NUM_GPU:
            options["num_gpu"] = int(settings.OLLAMA_NUM_GPU)
        # 本地模型同样是真实出站（只是不计费）：发请求前预扣、成功后按 usage 结算。
        reservation = self._begin_attempt(
            messages, model=real_model, source="local", max_output_tokens=0)
        attempt_started = time.monotonic()
        try:
            resp = requests.post(
                f"{settings.OLLAMA_BASE_URL}/api/chat",
                json={
                    "model": real_model,
                    "messages": messages,
                    "stream": False,
                    # keep_alive：聊天链路用短驻留档（默认120s）——连续对话复用
                    # 热模型；"0" 会让每次聊天冷启动重载，端到端预算必超时
                    # （见 settings.OLLAMA_CHAT_KEEP_ALIVE 注释）
                    "keep_alive": settings.OLLAMA_CHAT_KEEP_ALIVE,
                    "options": options,
                },
                timeout=effective_timeout,
                # localhost 的 Ollama 不走环境代理：沙箱/办公网代理转发本地长请求
                # 会显著变慢（实证 16s 钳制超时被杀，整轮降级规则引擎）
                proxies=local_direct_proxies(settings.OLLAMA_BASE_URL),
            )
        except Exception as e:
            self._note_attempt_failure(
                reservation, e, model=real_model,
                wait_ms=int((time.monotonic() - attempt_started) * 1000))
            raise
        if resp.status_code != 200:
            if reservation is not None:
                reservation.ledger.cancel_reservation(
                    reservation.ledger_id, reason=f"HTTP_{resp.status_code}")
            raise LLMUnknownError(
                f"Ollama 响应错误 {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        content = data.get("message", {}).get("content", "")
        # 记录 token 用量（Ollama 返回 eval_count / prompt_eval_count）
        usage = data.get("usage", {}) or {}
        in_t = usage.get("prompt_eval_count", 0)
        out_t = usage.get("eval_count", 0)
        total = usage.get("total_tokens") or (in_t + out_t)
        if total:
            self._token_tracker.record(
                total, source="local", input_tokens=in_t, output_tokens=out_t,
                model=real_model)
        if reservation is not None:
            try:
                if total:
                    reservation.ledger.settle_attempt(
                        reservation.ledger_id, actual_tokens=int(total),
                        input_tokens=int(in_t or 0),
                        output_tokens=int(out_t or 0), model=real_model,
                        wait_ms=int((time.monotonic() - attempt_started) * 1000))
                else:
                    reservation.ledger.settle_unknown(
                        reservation.ledger_id, reason="USAGE_MISSING",
                        wait_ms=int((time.monotonic() - attempt_started) * 1000))
            except Exception as settle_exc:  # noqa: BLE001
                logger.warning("结算本地调用尝试失败：%s", settle_exc)
        return content or ""
    def _classify_exception(self, e: Exception) -> Exception:
        """将 OpenAI 原生异常分类为项目内部异常"""
        error_msg = str(e).lower()
        if "timeout" in error_msg or "timed out" in error_msg:
            return LLMTimeoutError(f"LLM 请求超时（{settings.LLM_TIMEOUT}s）: {e}")
        if "auth" in error_msg or "key" in error_msg or "unauthorized" in error_msg or "401" in error_msg:
            return LLMAuthError(f"API 密钥失效: {e}")
        if "rate" in error_msg or "limit" in error_msg or "429" in error_msg:
            return LLMRateLimitError(f"请求频率限制: {e}")
        return LLMUnknownError(f"LLM 未知异常: {e}")

    def _extract_cache_hit(self, usage) -> int:
        """从 usage 提取上下文缓存命中 token 数。

        兼容两种字段：Chat Completions 的 prompt_tokens_details.cached_tokens，
        Responses API 的 input_tokens_details.cached_tokens（DeepSeek 自动管理缓存）。
        """
        try:
            details = (
                getattr(usage, "prompt_tokens_details", None)
                or getattr(usage, "input_tokens_details", None)
            )
            if details and getattr(details, "cached_tokens", None):
                return int(details.cached_tokens)
        except Exception:
            pass
        return 0

    @staticmethod
    def _messages_to_responses_input(messages: list):
        """把 Chat Completions 的 messages 转换为 Responses API 的 instructions + input。

        - 第一条 system 消息提升为 instructions（Responses API 约定）
        - 其余 system 消息保留为 system 角色 input item
        - user / assistant 消息原样保留
        """
        instructions = None
        items = []
        for m in messages or []:
            role = m.get("role", "user")
            content = m.get("content", "")
            if role == "system":
                if instructions is None:
                    instructions = content
                else:
                    items.append({"role": "system", "content": content})
            else:
                items.append({"role": role, "content": content})
        return instructions, items

    def _call_responses_api(self, messages: list, model_name: str, req_timeout: float,
                            temperature: Optional[float],
                            json_mode: bool = False):
        """Responses API 单次调用（非流式），统一由 chat() 外层循环负责重试。

        json_mode=True 时通过 text.format 声明式约束输出为合法 JSON（方案4），
        从源头消除 chat_json 的"生成→正则修复→重试"链路。

        返回 ``(文本, usage)``：usage 交回 chat() 统一记 TokenTracker 与任务账本，
        避免两条路径各记一次。
        """
        instructions, input_items = self._messages_to_responses_input(messages)
        request_kwargs = dict(
            model=model_name or settings.RESPONSES_MODEL,
            instructions=instructions or "You are a helpful assistant.",
            input=input_items,
            max_output_tokens=settings.LLM_MAX_TOKENS,
            temperature=temperature if temperature is not None else 0.7,
            timeout=self._request_timeout(req_timeout),
        )
        if json_mode:
            # 实测支持 json_object / json_schema / strict 三种写法；用最通用的 json_object
            request_kwargs["text"] = {"type": "json_object"}
        resp = self.client.responses.create(**request_kwargs)
        text = resp.output_text if hasattr(resp, "output_text") else ""
        return text, getattr(resp, "usage", None)

    def _chat_stream_responses(self, messages: list, model: Optional[str],
                               timeout: Optional[int]):
        """Responses API 语义化流式（方案1）。

        事件语义：output_text.delta 增量 → completed / incomplete / failed 明确结束态。
        调用方（routers/chat.py）据此区分"正常完成 / 被截断 / 失败"，无需再猜 DONE。
        """
        instructions, input_items = self._messages_to_responses_input(messages)
        deadline = self._budget_deadline()
        # 预算已耗尽时不能"照常发起再悄悄截断"：必须给调用方一个可见的中止标记
        if self._remaining_budget(deadline) <= 0:
            logger.warning("[budget] LLM_TOTAL_BUDGET=%ss 已耗尽，流式请求直接中止",
                           settings.LLM_TOTAL_BUDGET)
            yield (f"\n\n[响应超出预算已中止: "
                   f"LLM_TOTAL_BUDGET={settings.LLM_TOTAL_BUDGET}s]")
            return
        # 流式也是真实出站：发起前预扣一次，结束后按 usage 结算（拿不到就 unknown）。
        reservation = self._begin_attempt(
            messages, model=model or settings.RESPONSES_MODEL,
            max_output_tokens=settings.LLM_MAX_TOKENS)
        settled = False
        try:
            stream = self.client.responses.create(
                model=model or settings.RESPONSES_MODEL,
                instructions=instructions or "You are a helpful assistant.",
                input=input_items,
                max_output_tokens=settings.LLM_MAX_TOKENS,
                temperature=0.7,
                stream=True,
                timeout=self._request_timeout(clamp_timeout(
                    "cloud", timeout if timeout is not None else settings.LLM_TIMEOUT)),
            )
            for event in stream:
                if self._remaining_budget(deadline) <= 0:
                    logger.warning(
                        "[budget] 流式响应超过 LLM_TOTAL_BUDGET=%ss，提前结束",
                        settings.LLM_TOTAL_BUDGET)
                    # 截断必须可见：不能让调用方把半截回答当成完整回答
                    yield (f"\n\n[响应超出预算已截断: "
                           f"LLM_TOTAL_BUDGET={settings.LLM_TOTAL_BUDGET}s]")
                    break
                etype = getattr(event, "type", "")
                if etype == "response.output_text.delta":
                    delta = getattr(event, "delta", None)
                    if delta:
                        yield delta
                elif etype == "response.completed":
                    # 结束态：完整 response 挂载在 event.response，读取 usage 记录缓存命中
                    resp_obj = getattr(event, "response", None)
                    usage = getattr(resp_obj, "usage", None) if resp_obj else None
                    if usage:
                        self._token_tracker.record(
                            usage.total_tokens,
                            cached_tokens=self._extract_cache_hit(usage),
                            source="cloud",
                            input_tokens=getattr(usage, "input_tokens", 0) or 0,
                            output_tokens=getattr(usage, "output_tokens", 0) or 0,
                            model=model or settings.RESPONSES_MODEL,
                        )
                        try:
                            self._settle_attempt(
                                reservation, usage,
                                model=model or settings.RESPONSES_MODEL,
                                input_attr="input_tokens",
                                output_attr="output_tokens")
                            settled = True
                        except Exception as settle_exc:  # noqa: BLE001
                            logger.warning("结算流式调用尝试失败：%s", settle_exc)
                elif etype in ("response.incomplete", "response.failed"):
                    yield f"\n\n[响应未完成: {etype}]"
                    return
        except Exception as e:
            self._note_attempt_failure(reservation, e)
            yield f"\n\n[流式响应异常: {self._classify_exception(e)}]"
        finally:
            # 没有拿到 completed 的 usage：按 unknown 保留预扣，不写 0。
            if not settled and reservation is not None:
                try:
                    self._settle_attempt(
                        reservation, None, model=model or settings.RESPONSES_MODEL)
                except Exception:  # noqa: BLE001
                    pass


    # ---------------- 隔离测试替身（2026-11-01） ----------------
    #
    # 为什么必须单独给 chat 配替身：`pipeline_v32` 的 MODEL_STUB 只覆盖**文章生成**，
    # chat 走的是本文件的 `chat()`。只配一边就宣称"聊天零真实模型调用"是错的。
    #
    # 三个开关，都只在隔离环境设：
    #   MODEL_STUB_CHAT=1        启用替身（不调任何模型）
    #   MODEL_STUB_CHAT_DELAY=5  人为延迟（构造"上游太慢"）
    #   MODEL_STUB_CHAT_FAIL=1   人为失败（构造"上游报错"，验证调用方不伪装成功）
    #   MODEL_STUB_CHAT_COUNTER  每次调用追加一行，用于核对次数
    def _chat_stub(self, messages):
        if os.getenv("MODEL_STUB_CHAT", "").strip() not in ("1", "true", "yes"):
            return None
        # 计数日志只记序号，**不记用户消息内容**。
        # 之前记 `chat:{消息前 20 字}`，等于把健康原文顺手写进了测试日志 ——
        # 测试工具不该成为泄漏渠道。
        self._stub_seq = getattr(self, "_stub_seq", 0) + 1
        label = f"chat#{self._stub_seq}"
        counter = os.getenv("MODEL_STUB_CHAT_COUNTER", "").strip()
        if counter:
            try:
                with open(counter, "a", encoding="utf-8") as cf:
                    cf.write(label + "\n")
            except Exception:
                pass
        if os.getenv("MODEL_STUB_CHAT_FAIL", "").strip() in ("1", "true", "yes"):
            raise RuntimeError("测试替身：模拟上游模型失败")
        # 需要"模型返回结构化内容"的链路（如食物推荐）用文件给固定回复，
        # 否则替身只会返回一句中文，解析必然失败，那条分支就永远测不到。
        stub_file = os.getenv("MODEL_STUB_CHAT_FILE", "").strip()
        if stub_file:
            try:
                with open(stub_file, "r", encoding="utf-8") as sf:
                    return sf.read()
            except Exception:
                pass
        delay = os.getenv("MODEL_STUB_CHAT_DELAY", "").strip()
        if delay:
            try:
                sec = float(delay)
            except ValueError:
                sec = 0.0
            if sec > 0:
                time.sleep(sec)
        return "（测试替身回答）这是一段固定输出，用于隔离验证，未调用真实模型。"

    def chat(self, messages: list, model: Optional[str] = None, max_retries: int = 2,
             timeout: Optional[int] = None, temperature: Optional[float] = None,
             mode: Optional[str] = None, json_mode: bool = False) -> str:
        """带超时和重试的对话方法

        根据 LLM_MODE 分流：
        - cloud：调用 DeepSeek 云端 API（原有逻辑）
        - local：调用 Ollama 本地大模型

        timeout 参数：单次请求覆盖全局超时（如高性能演示模式可放宽），默认用 settings.LLM_TIMEOUT

        mode 参数：本次调用临时指定 local/cloud，仅本次生效，不修改全局 self._mode
        （None 时使用 self._mode，与原有行为完全一致）。用于消除并发线程间
        直接改写共享 _mode 导致的本地/云端调用串台。

        json_mode 参数：仅对云端 Responses API 生效（方案4）——通过 text.format
        声明式约束输出为合法 JSON，供 chat_json 使用；本地 Ollama 路径忽略该参数。

        重试策略：
        - 超时/限流：2 次递增间隔重试（1s, 2s）
        - 密钥失效：不重试，直接抛出 AuthError
        - 其他异常：重试 1 次
        """
        _stub = self._chat_stub(messages)
        if _stub is not None:
            return _stub

        # Token 超限检查
        if self._token_tracker.is_over_limit:
            raise LLMRateLimitError(f"今日 Token 用量已达上限（{settings.LLM_DAILY_TOKEN_LIMIT}）")

        # 本地模式分流（mode 参数局部生效，不修改 self._mode）
        effective_mode = mode or self._mode
        if effective_mode == "local":
            return self._ollama_chat(messages, timeout=timeout)

        # 云端模式（原有逻辑 / Responses API 开关分流）
        model_name = model or settings.DEEPSEEK_MODEL
        last_exception = None
        # 本次调用（含所有重试）的墙钟上限：LLM_TOTAL_BUDGET 真正生效的位置
        budget_deadline = self._budget_deadline()

        for attempt in range(max_retries + 1):
            remaining_budget = self._remaining_budget(budget_deadline)
            if remaining_budget <= 0:
                raise LLMTimeoutError(
                    f"LLM 调用总预算 {settings.LLM_TOTAL_BUDGET}s 已耗尽，放弃本轮请求")
            base_timeout = timeout if timeout is not None else settings.LLM_TIMEOUT
            # 钳到端到端剩余预算内：避免单阶段吃光整条链路的时间；
            # 再与总预算剩余取小，重试不会把总耗时拖过 LLM_TOTAL_BUDGET。
            req_timeout = min(
                clamp_timeout("cloud", base_timeout), remaining_budget)
            # 发请求前预扣：额度不够会在这里抛 BudgetExhausted（不重试、不发请求）。
            reservation = self._begin_attempt(
                messages, model=model_name,
                max_output_tokens=settings.LLM_MAX_TOKENS)
            attempt_started = time.monotonic()
            try:
                if settings.RESPONSES_API_ENABLED:
                    # 方案1：Responses API（仅 deepseek-v4-flash），语义化结束态
                    # 方案4：json_mode 时声明式约束 JSON 输出
                    content, usage = self._call_responses_api(
                        messages, model_name, req_timeout, temperature,
                        json_mode=json_mode)
                    input_attr, output_attr = "input_tokens", "output_tokens"
                else:
                    resp = self.client.chat.completions.create(
                        model=model_name,
                        messages=messages,
                        max_tokens=settings.LLM_MAX_TOKENS,
                        temperature=temperature if temperature is not None else 0.7,
                        timeout=self._request_timeout(req_timeout),
                    )
                    content = resp.choices[0].message.content
                    usage = getattr(resp, "usage", None)
                    input_attr, output_attr = "prompt_tokens", "completion_tokens"
                # 记录 Token 用量 + 缓存命中（旧日额度口径）
                if usage:
                    self._token_tracker.record(
                        usage.total_tokens,
                        cached_tokens=self._extract_cache_hit(usage),
                        source="cloud",
                        input_tokens=getattr(usage, input_attr, 0) or 0,
                        output_tokens=getattr(usage, output_attr, 0) or 0,
                        model=model_name,
                    )
                # 结算本次真实尝试（usage 缺失 → unknown，不会当成 0）
                try:
                    self._settle_attempt(
                        reservation, usage, model=model_name,
                        input_attr=input_attr, output_attr=output_attr,
                        wait_ms=int((time.monotonic() - attempt_started) * 1000))
                except Exception as settle_exc:  # noqa: BLE001 - 观测不得影响业务
                    logger.warning("结算 LLM 尝试失败：%s", settle_exc)
                return content if content else ""
            except LLMTimeoutError:
                # 总预算/请求预算耗尽是我们自己的判定，不要被重新归类成"未知异常"
                raise
            except Exception as e:
                # 预算拒单必须原样上抛：不能被分类成普通异常后继续重试。
                try:
                    from agent.team.contracts import BudgetExhausted
                    if isinstance(e, BudgetExhausted):
                        raise
                except ImportError:  # pragma: no cover
                    pass
                self._note_attempt_failure(
                    reservation, e, model=model_name,
                    wait_ms=int((time.monotonic() - attempt_started) * 1000))
                classified = self._classify_exception(e)
                last_exception = classified

                # 密钥失效——不重试，立即抛出
                if isinstance(classified, LLMAuthError):
                    raise classified

                # 预算已耗尽——不再重试。
                # 快速失败进下一级降级，远优于让用户对着转圈继续等：
                # 重试只会把 25s 的预算变成 25s + 1s + 25s。
                if deadline_expired():
                    logger.warning(
                        "[deadline] 预算已耗尽，跳过剩余 %d 次重试，直接进降级",
                        max_retries - attempt)
                    raise classified

                # 超时/限流——递增间隔重试；剩余总预算不够这次等待就直接失败
                if attempt < max_retries:
                    delay = (attempt + 1) * 1.0
                    if self._remaining_budget(budget_deadline) <= delay:
                        logger.warning(
                            "[budget] 剩余总预算不足以重试（需 %.1fs），放弃", delay)
                        raise LLMTimeoutError(
                            f"LLM 调用总预算 {settings.LLM_TOTAL_BUDGET}s 不足以完成重试")
                    time.sleep(delay)
                    continue

        raise last_exception

    def vision(self, images: list, prompt: str, model: Optional[str] = None,
               max_retries: int = 1, timeout: Optional[int] = None,
               temperature: float = 0.2) -> str:
        """多模态视觉理解：图片（dataURL 列表）→ 文本描述。

        P3-P3 多模态的入口。设计要点：
        - **只走云端 chat.completions**：`deepseek-flash` 原生多模态；
          本地 Ollama 7B 不承担视觉（也不该为此换模型）。
        - **走本类统一的 token 追踪与 deadline 钳制** —— 视觉调用与其他调用
          共用一个咽喉，否则"多模态烧了多少 token"在账上查不到。
        - 温度默认 0.2：识别任务要的是稳定复现，不是发挥。
        - 图片数量上限 4 张（防单请求烧爆预算）；失败按 chat() 同规则重试。

        images: ["data:image/jpeg;base64,...", ...]（前端压缩后的 dataURL）
        返回：模型产出的客观描述文本；调用失败按 classify 规则抛出（由调用方降级）。
        """
        if not images:
            return ""
        if self._token_tracker.is_over_limit:
            raise LLMRateLimitError(f"今日 Token 用量已达上限（{settings.LLM_DAILY_TOKEN_LIMIT}）")

        model_name = model or getattr(settings, "DEEPSEEK_VISION_MODEL", "deepseek-flash")
        content_parts: list = [{"type": "text", "text": prompt}]
        for url in list(images)[:4]:
            if isinstance(url, str) and url.strip():
                content_parts.append(
                    {"type": "image_url", "image_url": {"url": url}})
        if len(content_parts) == 1:
            return ""
        messages = [{"role": "user", "content": content_parts}]

        last_exception = None
        budget_deadline = self._budget_deadline()
        for attempt in range(max_retries + 1):
            remaining_budget = self._remaining_budget(budget_deadline)
            if remaining_budget <= 0:
                raise LLMTimeoutError(
                    f"视觉模型调用总预算 {settings.LLM_TOTAL_BUDGET}s 已耗尽")
            base_timeout = timeout if timeout is not None else settings.LLM_TIMEOUT
            req_timeout = min(
                clamp_timeout("cloud", base_timeout), remaining_budget)
            # 视觉调用同样是真实出站：发请求前预扣，成功后按 usage 结算。
            reservation = self._begin_attempt(
                messages, model=model_name,
                max_output_tokens=settings.LLM_MAX_TOKENS)
            attempt_started = time.monotonic()
            try:
                resp = self.client.chat.completions.create(
                    model=model_name,
                    messages=messages,
                    max_tokens=settings.LLM_MAX_TOKENS,
                    temperature=temperature,
                    timeout=self._request_timeout(req_timeout),
                )
                content = resp.choices[0].message.content
                usage = getattr(resp, "usage", None)
                if usage:
                    self._token_tracker.record(
                        usage.total_tokens,
                        cached_tokens=self._extract_cache_hit(usage),
                        source="cloud",
                        input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
                        output_tokens=getattr(usage, "completion_tokens", 0) or 0,
                        model=model_name,
                    )
                try:
                    self._settle_attempt(
                        reservation, usage, model=model_name,
                        wait_ms=int((time.monotonic() - attempt_started) * 1000))
                except Exception as settle_exc:  # noqa: BLE001
                    logger.warning("结算视觉调用尝试失败：%s", settle_exc)
                return content if content else ""
            except LLMTimeoutError:
                raise
            except Exception as e:
                try:
                    from agent.team.contracts import BudgetExhausted
                    if isinstance(e, BudgetExhausted):
                        raise
                except ImportError:  # pragma: no cover
                    pass
                self._note_attempt_failure(
                    reservation, e, model=model_name,
                    wait_ms=int((time.monotonic() - attempt_started) * 1000))
                classified = self._classify_exception(e)
                last_exception = classified
                if isinstance(classified, LLMAuthError):
                    raise classified
                if deadline_expired():
                    raise classified
                if attempt < max_retries:
                    if self._remaining_budget(budget_deadline) <= 1.0:
                        raise LLMTimeoutError(
                            f"视觉模型调用总预算 {settings.LLM_TOTAL_BUDGET}s 不足以完成重试")
                    time.sleep(1.0)
                    continue
        raise last_exception

    def chat_stream(self, messages: list, model: Optional[str] = None, timeout: Optional[int] = None):
        """流式对话（增强：增加超时 + 异常捕获）"""
        if settings.RESPONSES_API_ENABLED:
            # 方案1：Responses API 语义化流式（事件自带结束态，无需猜 DONE）
            yield from self._chat_stream_responses(messages, model, timeout)
            return

        model_name = model or settings.DEEPSEEK_MODEL
        budget_deadline = self._budget_deadline()
        if self._remaining_budget(budget_deadline) <= 0:
            logger.warning("[budget] LLM_TOTAL_BUDGET=%ss 已耗尽，流式请求直接中止",
                           settings.LLM_TOTAL_BUDGET)
            yield (f"\n\n[响应超出预算已中止: "
                   f"LLM_TOTAL_BUDGET={settings.LLM_TOTAL_BUDGET}s]")
            return
        reservation = self._begin_attempt(
            messages, model=model_name,
            max_output_tokens=settings.LLM_MAX_TOKENS)
        try:
            stream = self.client.chat.completions.create(
                model=model_name,
                messages=messages,
                max_tokens=settings.LLM_MAX_TOKENS,
                temperature=0.7,
                stream=True,
                timeout=self._request_timeout(clamp_timeout(
                    "cloud", timeout if timeout is not None else settings.LLM_TIMEOUT)),
            )
            for chunk in stream:
                # 流式场景无法在单次调用上硬切，按事件粒度检查墙钟总预算
                if self._remaining_budget(budget_deadline) <= 0:
                    logger.warning(
                        "[budget] 流式响应超过 LLM_TOTAL_BUDGET=%ss，提前结束",
                        settings.LLM_TOTAL_BUDGET)
                    # 截断必须可见，不能静默把半截回答当成完整回答
                    yield (f"\n\n[响应超出预算已截断: "
                           f"LLM_TOTAL_BUDGET={settings.LLM_TOTAL_BUDGET}s]")
                    break
                delta = chunk.choices[0].delta.content
                if delta:
                    yield delta
        except Exception as e:
            self._note_attempt_failure(reservation, e, model=model_name)
            yield f"\n\n[流式响应异常: {self._classify_exception(e)}]"
        finally:
            # 旧版流式不返回 usage：按 unknown 保留预扣，不写 0。
            if reservation is not None:
                try:
                    self._settle_attempt(reservation, None, model=model_name)
                except Exception:  # noqa: BLE001
                    pass

    def classify_difficulty(self, query: str) -> str:
        """（保持原有逻辑）"""
        score = 0
        high_kw = ["严重", "紧急", "异常", "报错", "无法", "卡死", "崩溃", "泄漏"]
        mid_kw = ["维修", "更换", "安装", "调试", "检查", "清洗", "保养", "校准"]
        low_kw = ["查询", "查看", "说明", "解释", "什么是", "如何", "步骤", "方法"]

        q = query.lower()
        for kw in high_kw:
            if kw in q:
                score += 3
        for kw in mid_kw:
            if kw in q:
                score += 2
        for kw in low_kw:
            if kw in q:
                score += 1
        if len(query) > 100:
            score += 2
        elif len(query) > 50:
            score += 1

        if score >= 6:
            return "high"
        elif score >= 3:
            return "medium"
        return "low"

    def safe_parse_json(self, text: str) -> dict:
        """（保持原有 JSON 解析逻辑）"""
        if not text or not isinstance(text, str):
            return {}

        text = text.strip()

        if text.startswith("```json"):
            text = text[7:]
        elif text.startswith("```"):
            text = text[3:]

        if text.endswith("```"):
            text = text[:-3]

        text = text.strip()

        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        # ---- 新增：把字符串内部的多行未转义字符先转义（Ollama qwen2.5 常见问题） ----
        escaped = self._escape_newlines_in_json_strings(text)
        if escaped and escaped != text:
            try:
                return json.loads(escaped)
            except json.JSONDecodeError:
                pass

        try:
            match = re.search(r'\{[\s\S]*\}', text)
            if match:
                candidate = match.group()
                try:
                    return json.loads(candidate)
                except json.JSONDecodeError:
                    # 也尝试对候选做字符串内换行转义
                    cand_esc = self._escape_newlines_in_json_strings(candidate)
                    if cand_esc and cand_esc != candidate:
                        try:
                            return json.loads(cand_esc)
                        except json.JSONDecodeError:
                            pass
                    fixed = self._fix_json(candidate)
                    if fixed:
                        return fixed
        except (json.JSONDecodeError, re.error):
            pass

        try:
            match = re.search(r'\[[\s\S]*\]', text)
            if match:
                candidate = match.group()
                try:
                    return {"items": json.loads(candidate)}
                except json.JSONDecodeError:
                    cand_esc = self._escape_newlines_in_json_strings(candidate)
                    if cand_esc and cand_esc != candidate:
                        try:
                            parsed = json.loads(cand_esc)
                            return {"items": parsed} if isinstance(parsed, list) else parsed
                        except json.JSONDecodeError:
                            pass
                    fixed = self._fix_json(candidate)
                    if fixed:
                        return {"items": fixed} if isinstance(fixed, list) else fixed
        except (json.JSONDecodeError, re.error):
            pass

        return {}

    def _escape_newlines_in_json_strings(self, text: str) -> str:
        """把 JSON 字符串字面量内部的换行/Tab/回车/未转义斜体引号等转义成合法的 JSON 转义序列。
        典型场景：qwen2.5 本地模型返回的 answer 里包含真实换行，导致 JSON 解析失败。
        """
        if not text:
            return text
        out = []
        in_string = False
        escape = False
        i = 0
        n = len(text)
        while i < n:
            ch = text[i]
            if not in_string:
                out.append(ch)
                if ch == '"' and not escape:
                    in_string = True
                escape = (ch == '\\' and not escape)
                i += 1
                continue
            # ---- in_string == True ----
            if escape:
                # 已经是转义字符，直接保留
                out.append(ch)
                escape = False
                i += 1
                continue
            if ch == '\\':
                out.append(ch)
                escape = True
                i += 1
                continue
            if ch == '"':
                # 字符串结束
                out.append(ch)
                in_string = False
                i += 1
                continue
            # 字符串内部：遇到控制字符转义
            if ch == '\n':
                out.append('\\n')
                i += 1
                continue
            if ch == '\r':
                # \r\n 合并成 \n
                if i + 1 < n and text[i + 1] == '\n':
                    out.append('\\n')
                    i += 2
                else:
                    out.append('\\n')
                    i += 1
                continue
            if ch == '\t':
                out.append('\\t')
                i += 1
                continue
            # 其他普通字符
            out.append(ch)
            i += 1
        return ''.join(out)

    def _fix_json(self, text: str):
        """尝试修复常见的 JSON 格式问题"""
        text = re.sub(r',\s*}', '}', text)
        text = re.sub(r',\s*]', ']', text)
        text = re.sub(r'"\s*:\s*"', '": "', text)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None

    def chat_json(self, messages: list, max_retries: int = 2, timeout: Optional[int] = None,
                  temperature: Optional[float] = None, mode: Optional[str] = None) -> dict:
        """带重试机制的 JSON 对话（复用 chat 的异常分类）

        mode 参数：本次调用临时指定 local/cloud，仅本次生效，不修改全局 self._mode
        （None 时使用全局模式，与原有行为完全一致）。

        方案4：当 RESPONSES_API_ENABLED 开启时自动启用 text.format json_object 约束，
        从源头保证合法 JSON；解析失败仍走原有"修复→重试"兜底。
        """
        for attempt in range(max_retries + 1):
            try:
                result = self.chat(messages, timeout=timeout, temperature=temperature,
                                   mode=mode, json_mode=settings.RESPONSES_API_ENABLED)
            except Exception as exc:
                # 预算拒单不能被吞成空 dict：否则调用方会继续走兜底/重试，
                # 把"已到上限"伪装成"模型没返回"。
                try:
                    from agent.team.contracts import BudgetExhausted
                except ImportError:  # pragma: no cover
                    BudgetExhausted = ()  # type: ignore[assignment]
                if BudgetExhausted and isinstance(exc, BudgetExhausted):
                    raise
                return {}

            parsed = self.safe_parse_json(result)

            if parsed:
                return parsed

            if attempt < max_retries:
                messages = messages + [
                    {"role": "assistant", "content": result},
                    {"role": "user", "content": "你上面的回复不是合法的JSON格式。请严格按照要求的JSON结构输出，不要包含任何markdown标记、解释文字或代码块标记，只输出纯JSON。"},
                ]

        return {}


llm = LLMRouter()
