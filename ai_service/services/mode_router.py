"""A/C 方案模式路由器 v1.0

负责四种 AI 咨询功能的双模式调度：

= 模式说明 =
1. 【正常模式】(high_performance=false, 默认)
   流程：向量知识库模板召回 → 本地 Ollama 模型改写(A方案) → 校验失败 → 回退云端 DeepSeek(C方案)
   优势：省云端 Token，高质量模板驱动，速度稍慢

2. 【高性能模式】(high_performance=true)
   流程：直接调用云端 DeepSeek 一次性生成(C方案)，跳过本地校验
   优势：响应速度最快，演示体验流畅；劣势：消耗更多云端 Token

= 四种接入功能 =
① 健康咨询问答 (chat/qa)      - 文字回答
② 一日饮食方案 (diet_plan)     - JSON 结构化
③ 食材菜谱推荐 (food_recommend)- JSON 结构化
④ 个性化运动方案 (exercise)    - JSON 结构化

= 云端校验规则（仅正常模式 C 方案回退后执行）=
- 饮食方案：总热量区间、菜品数量(≥3餐)、营养素字段齐全、提示项
- 菜谱推荐：必填字段(meal_plan/total_calories)、总蛋白、总热量
- 运动方案：周天数(≥3)、总运动时长、热身说明、慢病安全提示
- 健康问答：要点齐全(限盐/蔬果/运动/体重/酒精，高血压等慢病场景)
"""

import time
import json
import re
import uuid
import logging
from typing import Any, Dict, List, Optional, Tuple
from config.settings import settings
from context.health import bmi_band_pair
from local_fallback_engine import canonical_crowd, crowd_kb_name, crowd_display_name
from services.async_task_service import async_task_service

# Prompt 模板已拆至 prompts/ 包（数据与逻辑分离，避免大模块膨胀）。
# 统一经 registry 取用：它负责版本派生（内容哈希）、灰度选择、覆盖文件替换，
# 并自动把本次使用的 prompt_version 写入 trace —— 直接读字典会绕过版本化。
from prompts import get_prompt

logger = logging.getLogger(__name__)


def _content_len(content: Any) -> int:
    """计算 AI 输出内容的字符数（dict/list 取 JSON 长度）"""
    if content is None:
        return 0
    if isinstance(content, str):
        return len(content)
    try:
        return len(json.dumps(content, ensure_ascii=False))
    except Exception:
        return 0


def _content_preview(content: Any, max_chars: int = 160) -> str:
    """截取 AI 输出内容的前缀作为预览"""
    if content is None:
        return ""
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    text = text.replace("\r", " ").replace("\n", " ")
    return text[:max_chars] + ("…" if len(text) > max_chars else "")


# ============================================================
# 本地/云端校验规则 (仅正常模式下执行)
# ============================================================

def _template_body_len(content: Any) -> int:
    """模板正文长度（去掉【标题】【用户问题】等标记后的有效内容）。

    空壳模板（只有标题、没有正文）比没有模板更糟：模型会照着标题复读
    「【标题】问答模板｜老年人｜BMI正常｜…」并自行编正文。
    2026-10-19 抽样 130 条模板，21% 正文不足 20 字。
    """
    text = str(content or "")
    for marker in ("【专业回答】", "【回答】", "【参考答案】"):
        if marker in text:
            text = text.split(marker, 1)[1]
            break
    return len(text.strip())


def _validate_diet_plan(result: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """一日饮食方案校验"""
    issues = []
    if not isinstance(result, dict):
        return False, ["输出不是字典格式"]

    # 必填字段
    required = ["daily_plan", "total_calories", "nutrition_breakdown"]
    for f in required:
        if f not in result:
            issues.append(f"缺少必填字段: {f}")

    # 至少3餐
    dp = result.get("daily_plan", {})
    meal_count = sum(1 for v in dp.values() if isinstance(v, list) and len(v) > 0)
    if meal_count < 3:
        issues.append(f"餐次数量不足: {meal_count}/3")

    # 热量合理区间 800-4000
    cal = result.get("total_calories", 0)
    if isinstance(cal, (int, float)) and (cal < 800 or cal > 4000):
        issues.append(f"总热量超出合理区间: {cal}")

    return len(issues) == 0, issues


def _validate_food_recommend(result: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """食材菜谱推荐校验"""
    issues = []
    if not isinstance(result, dict):
        return False, ["输出不是字典格式"]

    if "meal_plan" not in result:
        issues.append("缺少必填字段: meal_plan")
    else:
        mp = result.get("meal_plan", [])
        if not isinstance(mp, list) or len(mp) < 3:
            issues.append(f"菜谱数量不足: {len(mp) if isinstance(mp, list) else 0}/3")

    # 总热量区间
    tc = result.get("total_calories", 0)
    if isinstance(tc, (int, float)) and (tc < 500 or tc > 4500):
        issues.append(f"总热量超出合理区间: {tc}")

    return len(issues) == 0, issues


def _validate_exercise(result: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """运动方案校验"""
    issues = []
    if not isinstance(result, dict):
        return False, ["输出不是字典格式"]

    if "weekly_schedule" not in result:
        issues.append("缺少必填字段: weekly_schedule")
    else:
        ws = result.get("weekly_schedule", [])
        if not isinstance(ws, list) or len(ws) < 3:
            issues.append(f"周运动天数不足: {len(ws) if isinstance(ws, list) else 0}/3")

    # WHO 建议上限300分钟
    total_min = result.get("weekly_total_minutes", 0)
    if isinstance(total_min, (int, float)) and total_min > 300:
        issues.append(f"周运动总时长超出WHO建议上限: {total_min}分钟(上限300)")

    return len(issues) == 0, issues


def _validate_qa(result: str, chronic_diseases: List[str] = None) -> Tuple[bool, List[str]]:
    """健康问答要点校验（慢病特定要点）"""
    issues = []
    if not result or not isinstance(result, str) or len(result.strip()) < 50:
        issues.append("回答过短或为空")
        return False, issues

    # 结构化输出（食谱/计划等，以 { 开头）必须是合法 JSON：
    # 本地模型偶发产出 `"amount": 2个` 等非严格 JSON，修复失败时在此拦截并回退 C 方案。
    stripped = result.strip()
    if stripped.startswith("{"):
        try:
            json.loads(stripped)
        except Exception:
            issues.append("输出以JSON对象开头但非合法JSON")

    # 慢病场景：高血压要点检查
    text = result
    cd = chronic_diseases or []
    if any(h in " ".join(cd) for h in ["高血压", "血压", "hypertension"]):
        key_points = ["盐", "运动", "体重", "酒"]
        missing = [kp for kp in key_points if kp not in text]
        if missing:
            issues.append(f"高血压建议缺少要点: {', '.join(missing)}")

    # 糖尿病场景
    if any(h in " ".join(cd) for h in ["糖尿病", "血糖", "diabetes"]):
        key_points = ["GI", "碳水", "运动"]
        missing = [kp for kp in key_points if kp not in text]
        if missing:
            issues.append(f"糖尿病建议缺少要点: {', '.join(missing)}")

    return len(issues) == 0, issues


VALIDATORS = {
    "qa": _validate_qa,
    "diet_plan": _validate_diet_plan,
    "food_recommend": _validate_food_recommend,
    "exercise": _validate_exercise,
}


# ============================================================
# 主路由器
# ============================================================

class ModeRouter:
    """A/C 方案双模式路由器（附带C方案知识库自增长闭环）"""

    # 主题重复判定阈值（向量余弦相似度；同主题完全一致文本实测 0.52~0.74，异方向 0.19~0.42）
    # 配合结构化匹配（func/人群/BMI 一致）使用，避免跨主题误判
    DUP_SIMILARITY_THRESHOLD = 0.45
    # 是否开启C方案结果入库（默认开启，可通过 init 的开关关闭）
    AUTO_INGEST_C_RESULTS = True

    def __init__(self):
        self._llm = None        # 注入：LLMRouter 实例
        self._retriever = None  # 注入：向量检索器
        self._local_engine = None  # 注入：本地兜底引擎
        self._auto_ingest = True
        self._dedup_service = None  # 四层去重服务
        self._relevance_check = False  # 本地大模型相关性校验开关

    def init(self, llm, retriever, local_engine=None, auto_ingest: bool = True):
        """注入依赖（由 orchestrator 初始化时调用）"""
        self._llm = llm
        self._retriever = retriever
        self._local_engine = local_engine
        self._auto_ingest = auto_ingest and self.AUTO_INGEST_C_RESULTS

        # 初始化四层去重服务
        try:
            from services.kb_dedup_service import KBDedupService
            from config.settings import settings
            self._dedup_service = KBDedupService(retriever, llm=llm)
            self._relevance_check = settings.KB_LOCAL_RELEVANCE_CHECK
            logger.info(f"[mode_router] 去重服务已启用 | 相关性校验={self._relevance_check} | 双层存储={settings.KB_DUAL_LAYER_STORAGE}")
        except Exception as e:
            logger.warning(f"[mode_router] 去重服务初始化失败，降级为原有逻辑: {e}")
            self._dedup_service = None

    # ---------- 通用入口 ----------

    @staticmethod
    def _publish_route(route: str) -> None:
        """把实际执行的路由写入请求级 trace。

        改造前 ``route`` 只出现在返回体里，**没有任何地方落库** —— 于是
        trace 表的 route 列恒为 NULL，「降级率」这个指标永远读不到值。
        没有降级可见性，就等于把故障当成正常运行：本项目的三级降级
        （云端 → A 模板 → 本地规则引擎）每天都在触发，却无人知晓。

        除路由名外还写入 ``degraded``（由 ``end_trace`` 依据路由标记派生）。
        不在请求上下文时是空操作，不影响其他调用方。
        """
        try:
            from observability import note_route
            note_route(route)
        except Exception as e:
            logger.debug(f"[mode_router] route 埋点失败（已忽略）: {e}")

    def route(self, func_type: str, high_performance: bool = False, **kwargs) -> Dict[str, Any]:
        """统一路由入口（含运动方案的**人群安全兜底**）。

        参数:
            func_type: qa / diet_plan / food_recommend / exercise
            high_performance: True=高性能模式(直接云端无校验)；False=正常模式(模板→本地→回退)
            **kwargs: 各功能的实际参数

        返回:
            {
              "result": 实际结果（dict或str）,
              "mode": "high_performance" / "normal",
              "route": "C_direct" / "A_template_local" / "C_fallback" / "C_direct_fallback_local" / "A_template_local",
              "timing_ms": {...},
              "validation": {"passed": True/False, "issues": [...]} (仅normal模式)
            }

        运动方案在返回前统一做一次 ``ensure_crowd_precautions``：
        A/B/C 三条路径、模板直出与模型生成，都会经过这里，避免"某条路径漏掉安全提示"。
        """
        resp = self._route_core(func_type, high_performance, **kwargs)
        if func_type in ("exercise", "diet_plan", "food_recommend"):
            self._apply_crowd_safety(resp, func_type=func_type, **kwargs)
        return resp

    def _apply_crowd_safety(self, resp: Dict[str, Any], func_type: str = "", **kwargs) -> None:
        """给能力产物补人群相关的安全/营养提示（幂等；失败只记 debug，不影响主链路）。

        - ``exercise``：补 ``precautions``（安全底线）
        - ``diet_plan`` / ``food_recommend``：补 ``tips``（营养要点）
        """
        try:
            profile = kwargs.get("user_profile") or {}
            crowd = ""
            if isinstance(profile, dict):
                crowd = str(profile.get("crowd_type") or profile.get("crowdType") or "")
            # food_recommend 的位置参数是 (ingredients, crowd_type, goal)，没有 user_profile；
            # 不取这个字段，菜谱的人群补齐会静默失效。
            if not crowd:
                crowd = str(kwargs.get("crowd_type") or "")
            chronic = kwargs.get("chronic_diseases") or (
                profile.get("chronic_diseases") if isinstance(profile, dict) else []) or []
            result = resp.get("result")
            if not isinstance(result, dict):
                return

            # 目标由调用方决定，模型只负责内容：模型在 JSON 里自填的 goal 常常是
            # 通用词（实测给老年人膳食填了「减肥」），会把人群默认目标覆盖掉。
            passed_goal = str(kwargs.get("goal") or "").strip()
            if func_type == "diet_plan" and passed_goal:
                result["goal"] = passed_goal

            if func_type == "exercise":
                from services.safety_precautions import ensure_crowd_precautions
                field = "precautions"
                before = len(result.get(field) or [])
                final = ensure_crowd_precautions(result, crowd, chronic)
            else:
                from services.nutrition_tips import ensure_nutrition_tips
                field = "tips"
                before = len(result.get(field) or [])
                final = ensure_nutrition_tips(result, func_type, crowd, chronic)

            if len(final) > before:
                resp.setdefault("trace", []).append({
                    "key": "crowd_enrich",
                    "step": "人群要点补齐（确定性兜底）",
                    "data": {"func_type": func_type, "crowd": crowd,
                             "added": len(final) - before, "total": len(final)},
                })
        except Exception as e:  # 增益能力，绝不阻断
            logger.debug("[人群要点补齐跳过] %s", e)

    def _route_core(self, func_type: str, high_performance: bool = False, **kwargs) -> Dict[str, Any]:
        """真正的路由实现（A/B/C 三档）。"""
        start = time.time()
        timing = {}
        trace = []  # 流水线断点：记录每个阶段的真实中间数据（供前端流水线逐步展示）

        if high_performance:
            # ============= 高性能模式：直接 C 方案，跳过校验；云端失败自动回退本地兜底 =============
            t0 = time.time()
            resp_extra = {}
            try:
                result = self._run_cloud(func_type, timeout=settings.LLM_TIMEOUT_HIGH_PERF,
                                         use_fewshot=False, **kwargs)
                timing["cloud_ms"] = round((time.time() - t0) * 1000)
                route = "C_direct"
                trace.append({"key": "cloud", "step": "云端大模型直接生成（C方案·高性能）",
                              "data": {"model": "deepseek", "output_chars": _content_len(result),
                                       "output_preview": _content_preview(result, 160)}})
            except Exception as e:
                # 云端异常（限流/断网/额度耗尽）→ 本地引擎兜底（保证用户可用）
                logger.warning(f"[高性能模式C失败回退本地] {func_type} err={type(e).__name__}: {e}")
                t_local = time.time()
                result = self._local_fallback(func_type, **kwargs)
                timing["cloud_fail_ms"] = round((t_local - t0) * 1000)
                timing["local_fallback_ms"] = round((time.time() - t_local) * 1000)
                route = "C_direct_fallback_local"
                resp_extra = {"cloud_error": f"{type(e).__name__}: {str(e)[:200]}"}
                trace.append({"key": "cloud", "step": "云端大模型直接生成（C方案·高性能）",
                              "data": {"model": "deepseek", "output_chars": 0, "error": str(e)[:200]}})
                trace.append({"key": "local_fallback", "step": "云端失败→本地规则引擎兜底",
                              "data": {"output_chars": _content_len(result), "output_preview": _content_preview(result, 160)}})
            timing["total_ms"] = round((time.time() - start) * 1000)

            resp = {
                "result": result,
                "mode": "high_performance",
                "route": route,
                "timing_ms": timing,
                "validation": {"skipped": True, "reason": "high_performance模式"},
                "trace": trace,
            }
            if resp_extra:
                resp.update(resp_extra)
            # 闭环：仅记录无原文的生成指纹，供知识审核流程观察
            # 高性能模式 → 后台线程执行，主流程立即返回；失败仅记日志
            if route == "C_direct":
                try:
                    async_task_service._executor.submit(
                        self._ingest_c_result_async, func_type, result, "C_direct", kwargs)
                except Exception as e:
                    logger.debug(f"[C_direct异步入库提交失败] {e}")
            # 本地大模型相关性校验（耗时本地 LLM 调用）
            # 高性能模式 → 后台线程执行，结果异步注入 validation.relevance；失败仅记日志
            try:
                async_task_service._executor.submit(
                    self._apply_relevance_check_async, resp, func_type, result, kwargs)
            except Exception as e:
                logger.debug(f"[相关性校验异步提交失败] {e}")
            self._publish_route(route)
            return resp

        else:
            # ============= 正常模式：A → 失败 → C 带校验；C异常再回退A结果 =============

            # Stage 1: 模板召回 + 本地改写 (A方案)
            t1 = time.time()
            template_content, skip_llm, retrieve_info = self._retrieve_template(func_type, **kwargs)
            timing["retrieve_ms"] = round((time.time() - t1) * 1000)
            trace.append({"key": "template_recall", "step": "知识库模板召回",
                          "data": retrieve_info})

            t2 = time.time()
            if skip_llm and template_content:
                # 极高相似度命中：直接返回模板原文，跳过本地改写（0 token）
                if func_type == "qa":
                    a_result = template_content
                else:
                    try:
                        a_result = json.loads(template_content)
                    except Exception:
                        # 模板非合法 JSON → 回退本地改写
                        a_result = self._run_local_rewrite(func_type, template_content, **kwargs)
                trace.append({"key": "template_hit", "step": "模板极高相似度命中",
                              "data": {"similarity": retrieve_info.get("top_similarity"),
                                       "skip_llm": True, "token_cost": 0,
                                       "mode": "直接返回模板原文（0 token）"}})
            else:
                a_result = self._run_local_rewrite(func_type, template_content, **kwargs)
                trace.append({"key": "local_rewrite", "step": "本地大模型生成（A方案）",
                              "data": {"template_used": bool(template_content and template_content.strip()),
                                       "model": "ollama(qwen2.5-7b)",
                                       "output_chars": _content_len(a_result),
                                       "output_preview": _content_preview(a_result, 200)}})
            timing["local_rewrite_ms"] = round((time.time() - t2) * 1000)

            # Stage 2: 校验 A 方案输出
            validator = VALIDATORS.get(func_type)
            t3 = time.time()
            if func_type == "qa":
                chronic = kwargs.get("chronic_diseases") or kwargs.get("user_profile", {}).get("chronic_diseases", [])
                a_passed, a_issues = validator(a_result, chronic) if validator else (True, [])
            else:
                a_passed, a_issues = validator(a_result) if validator else (True, [])
            timing["validate_a_ms"] = round((time.time() - t3) * 1000)
            trace.append({"key": "validate_a", "step": "A方案质量校验",
                          "data": {"passed": bool(a_passed), "issues": a_issues or [],
                                   "validator": validator.__name__ if validator else "none"}})

            if a_passed:
                timing["total_ms"] = round((time.time() - start) * 1000)
                resp = {
                    "result": a_result,
                    "mode": "normal",
                    "route": "A_template_local",
                    "timing_ms": timing,
                    "validation": {"passed": True, "stage": "A", "issues": a_issues},
                    "trace": trace,
                }
                self._apply_relevance_check(resp, func_type, a_result, **kwargs)
                self._publish_route("A_template_local")
                return resp

            # Stage 3: A 方案校验不通过 → 回退 C 方案 (带校验)
            cloud_error = None
            c_result = None
            c_passed = False
            c_issues = []
            t4 = time.time()
            try:
                c_result = self._run_cloud(func_type, **kwargs)
                timing["cloud_fallback_ms"] = round((time.time() - t4) * 1000)
                trace.append({"key": "cloud", "step": "云端大模型生成（C方案回退）",
                              "data": {"model": "deepseek", "output_chars": _content_len(c_result),
                                       "output_preview": _content_preview(c_result, 200)}})
            except Exception as e:
                # C 方案异常：如额度耗尽/网络异常 → 仍然返回A方案结果，route 保持 A_template_local，标注 c_fallback_failed
                cloud_error = f"{type(e).__name__}: {str(e)[:300]}"
                logger.warning(f"[C回退失败，沿用A方案] {func_type} err={cloud_error}")
                timing["cloud_fallback_ms"] = round((time.time() - t4) * 1000)
                final_result = a_result
                trace.append({"key": "cloud", "step": "云端大模型生成（C方案回退）",
                              "data": {"model": "deepseek", "output_chars": 0, "error": cloud_error}})
                trace.append({"key": "c_validation", "step": "C方案校验",
                              "data": {"passed": False, "issues": ["云端调用失败，沿用A方案结果"], "cloud_error": cloud_error}})
                resp = {
                    "result": final_result,
                    "mode": "normal",
                    "route": "A_template_local",
                    "timing_ms": timing,
                    "validation": {
                        "passed": True,  # A方案已不通过但C失败，仍然降级返回；用passed=True保证前端正常解析
                        "stage": "A_C_fallback_failed",
                        "a_issues": a_issues,
                        "c_fallback_error": cloud_error,
                    },
                    "trace": trace,
                }
                timing["total_ms"] = round((time.time() - start) * 1000)
                resp["timing_ms"] = timing
                # 云端回退失败 → 沿用 A 方案。这是**降级**，必须留痕：
                # route 保持 A_template_local（前端兼容），validation.stage 标出真实原因。
                self._publish_route("A_template_local")
                return resp

            # C 方案成功：再校验
            t5 = time.time()
            if func_type == "qa":
                chronic = kwargs.get("chronic_diseases") or kwargs.get("user_profile", {}).get("chronic_diseases", [])
                c_passed, c_issues = validator(c_result, chronic) if validator else (True, [])
            else:
                c_passed, c_issues = validator(c_result) if validator else (True, [])
            timing["validate_c_ms"] = round((time.time() - t5) * 1000)
            trace.append({"key": "c_validation", "step": "C方案质量校验",
                          "data": {"passed": bool(c_passed), "issues": c_issues or [],
                                   "validator": validator.__name__ if validator else "none"}})

            timing["total_ms"] = round((time.time() - start) * 1000)

            final_result = c_result if c_passed else (a_result if a_result else c_result)
            resp = {
                "result": final_result,
                "mode": "normal",
                "route": "C_fallback",
                "timing_ms": timing,
                "validation": {
                    "passed": c_passed,
                    "stage": "C_fallback",
                    "a_issues": a_issues,
                    "c_issues": c_issues,
                },
                "trace": trace,
            }
            if cloud_error:
                resp["cloud_error"] = cloud_error
            # 闭环：记录C回退的改进信号，不写入正式知识或共享模板
            if c_result is not None:
                try:
                    ingest_result = self._ingest_c_result(func_type, final_result, trigger_route="C_fallback", **kwargs)
                    trace.append({"key": "ingest", "step": "知识改进信号记录",
                                  "data": {**(ingest_result or {"ingested": False}), "trigger_route": "C_fallback"}})
                except Exception as e:
                    logger.debug(f"[C_fallback入库忽略] {e}")
            # 本地大模型相关性校验
            self._apply_relevance_check(resp, func_type, final_result, **kwargs)
            self._publish_route("C_fallback")
            return resp

    # ---------- 内部方法 ----------

    def _retrieve_template(self, func_type: str, **kwargs) -> Tuple[str, bool, Dict[str, Any]]:
        """向量知识库模板召回（无匹配则返回空）

        返回: (template_text, skip_llm, info)
        - template_text: 命中的模板正文（多条用换行拼接）
        - skip_llm: 极高相似度命中时 True，调用方可直接返回模板跳过本地改写（0 token）
        - info: 召回过程的真实统计（query/crowd/候选数/过滤数/最高相似度），供流水线断点展示
        人群标签先规范化（糖尿病患者→糖尿病），再用 KB 长名做 where 预过滤。
        """
        empty_info = {"query": "", "target_crowd": "", "candidates": 0, "filtered": 0,
                      "top_similarity": None, "matched": False, "skip_llm": False,
                      "min_similarity": getattr(settings, "TEMPLATE_MIN_SIMILARITY", 0.5),
                      "skip_threshold": getattr(settings, "TEMPLATE_MATCH_SKIP_LLM_THRESHOLD", 0.95)}
        if not self._retriever or self._retriever.count() == 0:
            return "", False, empty_info

        # 确定人群（KB 长名，用于 where 过滤）
        crowd_raw = ""
        if func_type in ("qa", "diet_plan", "exercise"):
            up = kwargs.get("user_profile", {}) or {}
            crowd_raw = up.get("crowd_type") or up.get("crowdType") or ""
        elif func_type == "food_recommend":
            crowd_raw = kwargs.get("crowd_type", "")
        kb_crowd = crowd_kb_name(crowd_raw) if crowd_raw else ""

        # 构造检索 query
        query_parts = []
        if func_type == "qa":
            query_parts.append(kwargs.get("question", ""))
        elif func_type == "diet_plan":
            up = kwargs.get("user_profile", {})
            query_parts.append(f"{crowd_display_name(crowd_raw)} {kwargs.get('goal','')} 一日膳食方案 三餐模板")
        elif func_type == "food_recommend":
            ings = kwargs.get("ingredients", [])
            query_parts.append(f"{crowd_display_name(crowd_raw)} 食材菜谱推荐 {' '.join(ings[:3])}")
        elif func_type == "exercise":
            up = kwargs.get("user_profile", {})
            chronic = " ".join(kwargs.get("chronic_diseases") or [])
            query_parts.append(f"{crowd_display_name(crowd_raw)} {kwargs.get('goal','')} {chronic} 一周运动方案")

        query = " ".join(filter(None, query_parts)).strip()
        if not query:
            empty_info["query"] = query
            return "", False, empty_info

        try:
            # 模板召回限定 kb_templates 集合（物理隔离后不再全库检索）
            # 多拉候选，按相似度过滤，命中不足返回空
            results = self._retriever.search(
                query, top_k=5, target_crowd=kb_crowd, collections=["kb_templates"]
            )
            min_sim = settings.TEMPLATE_MIN_SIMILARITY
            skip_th = settings.TEMPLATE_MATCH_SKIP_LLM_THRESHOLD
            # 空壳模板比没有模板更糟：模型会照着标题复读「【标题】问答模板｜…」
            # 并自行编正文（2026-10-19 实测，抽样 130 条里 21% 正文不足 20 字）。
            # 这里按"正文是否可用"过滤，全部不合格就当作未命中，走完整生成。
            filtered = [r for r in results
                        if r.get("similarity", 0) >= min_sim
                        and _template_body_len(r.get("content")) >= 20]
            info = {
                "query": query,
                "target_crowd": kb_crowd,
                "candidates": len(results),
                "filtered": len(filtered),
                "top_similarity": round(float(filtered[0].get("similarity", 0)), 4) if filtered else None,
                "matched": bool(filtered),
                "skip_llm": False,
                "min_similarity": min_sim,
                "skip_threshold": skip_th,
            }
            if not filtered:
                return "", False, info
            # 极高匹配（≥0.95）直接返回模板原文，跳过 LLM 改写（0 token 消耗）
            skip_llm = filtered[0].get("similarity", 0) >= skip_th
            info["skip_llm"] = skip_llm
            return "\n".join(r.get("content", "") for r in filtered[:2]), skip_llm, info
        except Exception:
            logger.debug("知识注入失败，按无知识继续")
            return "", False, empty_info

    def _run_local_rewrite(self, func_type: str, template: str, **kwargs) -> Any:
        """A方案：本地 Ollama 生成

        - 模板命中：基于模板改写（REWRITE_PROMPTS）
        - 模板未命中：本地 LLM 直接生成（CLOUD_PROMPTS，mode=local）
        - 本地 LLM 失败：回退本地规则引擎兜底
        """

        # 模板未命中：本地 LLM 直接生成（CLOUD_PROMPTS 构造 prompt，强制 mode=local）
        if not template or not template.strip():
            # 注意：模板取自 CLOUD_PROMPTS（云端模板），只变 LLM 后端，故 mode 传 cloud
            prompt_template = get_prompt(func_type, "cloud", user_id=kwargs.get("user_id"))
            if not prompt_template:
                return self._local_fallback(func_type, **kwargs)
            try:
                fmt_params = self._build_prompt_params(func_type, "", **kwargs)
                prompt = prompt_template.format(**fmt_params)
                # few-shot 注入：从飞轮样本库召回相似历史优质回答，拼进 system message
                system_content = "你是专业的健康/营养/运动专家。严格按照要求输出。"
                system_content = self._inject_fewshot(system_content, kwargs.get("question", ""), func_type)
                messages = [
                    {"role": "system", "content": system_content},
                    {"role": "user", "content": prompt},
                ]
                if func_type == "qa":
                    output = self._llm.chat(messages, max_retries=1, mode="local")
                else:
                    output = self._llm.chat_json(messages, max_retries=1, mode="local")
                if func_type != "qa" and (not output or not isinstance(output, dict)):
                    return self._local_fallback(func_type, **kwargs)
                return output
            except Exception as e:
                # 本地 LLM 失败，退回本地规则引擎。
                # **必须记日志**：改造前这里是裸 `except: return fallback`，
                # LLM 失败在生产日志里毫无痕迹 —— 运维看到的一切正常，
                # 而用户拿到的是兜底话术。静默的失败比响亮的失败难查十倍。
                logger.warning(
                    "[A方案-本地LLM失败，退规则引擎] func_type=%s err=%s: %s",
                    func_type, type(e).__name__, str(e)[:300])
                return self._local_fallback(func_type, **kwargs)

        # 模板命中：本地 LLM 基于模板改写
        prompt_template = get_prompt(func_type, "rewrite", user_id=kwargs.get("user_id"))
        if not prompt_template:
            return self._local_fallback(func_type, **kwargs)

        try:
            # 构造 prompt 参数
            fmt_params = self._build_prompt_params(func_type, template, **kwargs)
            prompt = prompt_template.format(**fmt_params)

            # few-shot 注入：从飞轮样本库召回相似历史优质回答，拼进 system message
            system_content = "你是专业的健康内容改写助手。严格按照要求输出。"
            system_content = self._inject_fewshot(system_content, kwargs.get("question", ""), func_type)
            messages = [
                {"role": "system", "content": system_content},
                {"role": "user", "content": prompt},
            ]

            # 强制本地模式调用（mode 参数本次调用局部生效，不修改共享 _mode，避免并发串台）
            if func_type == "qa":
                output = self._llm.chat(messages, max_retries=1, mode="local")
            else:
                output = self._llm.chat_json(messages, max_retries=1, mode="local")

            # 食谱等结构化需求：本地模型常输出 `"amount": 2个` 这类非严格 JSON。
            # qa 分支返回文本，若形如 JSON 对象则尝试校验并修复，避免非法 JSON 一路透传到前端。
            if func_type == "qa" and isinstance(output, str):
                stripped = output.strip()
                if stripped.startswith("{"):
                    try:
                        json.loads(stripped)
                    except Exception:
                        from utils.json_utils import repair_common_issues
                        repaired = repair_common_issues(stripped)
                        try:
                            json.loads(repaired)
                            output = repaired
                        except Exception:
                            logger.debug("JSON 修复失败，保持原样由下游判定")
                            pass  # 修复失败保持原样，由下游 _validate_qa 判定后回退 C 方案

            # 结构化校验：确保 JSON 不为空
            if func_type != "qa" and (not output or not isinstance(output, dict)):
                return self._local_fallback(func_type, **kwargs)
            return output

        except Exception as e:
            # 本地 LLM 失败，退回本地规则引擎。同上：必须留日志。
            logger.warning(
                "[A方案-本地LLM改写失败，退规则引擎] func_type=%s err=%s: %s",
                func_type, type(e).__name__, str(e)[:300])
            return self._local_fallback(func_type, **kwargs)

    def _run_cloud(self, func_type: str, timeout: Optional[int] = None,
                   use_fewshot: bool = True, **kwargs) -> Any:
        """C方案：云端 DeepSeek 一次性生成

        timeout: 单次请求超时覆盖（高性能演示模式可放宽，默认用 settings.LLM_TIMEOUT）
        use_fewshot: 是否注入飞轮 few-shot（默认 True）。
            - C_fallback（A 校验失败后的生产回退）保持 True —— 与 A 层同收口，
              保证两条路径的回答口径一致；
            - C_direct（高性能演示模式）由调用方传 False —— 演示要的是速度，
              且参考块额外占 ~700 token，不花在这个场景上。
        """
        prompt_template = get_prompt(func_type, "cloud", user_id=kwargs.get("user_id"))
        if not prompt_template:
            return {} if func_type != "qa" else ""

        fmt_params = self._build_prompt_params(func_type, "", **kwargs)
        prompt = prompt_template.format(**fmt_params)

        system_content = "你是专业的健康/营养/运动专家。严格按照要求输出。"
        if use_fewshot:
            system_content = self._inject_fewshot(
                system_content, kwargs.get("question", ""), func_type)
        messages = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": prompt},
        ]

        # 强制云端模式（mode 参数本次调用局部生效，不修改共享 _mode，避免并发串台）
        if func_type == "qa":
            output = self._llm.chat(messages, max_retries=2, timeout=timeout, mode="cloud")
        else:
            output = self._llm.chat_json(messages, max_retries=2, timeout=timeout, mode="cloud")

        return output

    def stream_qa(self, high_performance: bool = False, **kwargs) -> Any:
        """QA 真流式：返回云端流式增量生成器（高性能模式专用，逐字/逐句推送）

        与 _run_cloud("qa") 共用 CLOUD_PROMPTS["qa"] 的 prompt 构造，
        仅将非流式 chat 替换为 chat_stream（OpenAI stream=True 流式接口）。
        每次迭代 yield 一段增量文本；异常时 LLMRouter.chat_stream 内部
        会 yield 一条 "[流式响应异常: ...]" 标记，不主动抛出。

        返回: 同步生成器（每次 yield str），调用方用 asyncio.to_thread 桥接。
        """
        prompt_template = get_prompt("qa", "cloud", user_id=kwargs.get("user_id"))
        if not prompt_template or not self._llm:
            return (x for x in [])
        # 端到端预算：流式超时同样受剩余预算约束（本 generator 在后台线程消费，
        # 若在请求线程内被启动则 contextvars 仍生效；不受控时 clamp 原样返回）
        from runtime.deadline import clamp_timeout
        timeout = clamp_timeout(
            "cloud",
            settings.LLM_TIMEOUT_HIGH_PERF if high_performance else settings.LLM_TIMEOUT)
        # func_type 已由 stream_qa 显式指定为 "qa"，需从 kwargs 中剔除，
        # 否则 _build_prompt_params("qa", "", **kwargs) 会因 func_type 双重传入抛 TypeError
        kwargs.pop("func_type", None)
        fmt_params = self._build_prompt_params("qa", "", **kwargs)
        prompt = prompt_template.format(**fmt_params)
        messages = [
            {"role": "system", "content": "你是专业的健康/营养/运动专家。严格按照要求输出。"},
            {"role": "user", "content": prompt},
        ]
        return self._llm.chat_stream(messages, timeout=timeout)

    # ---------- 工具方法 ----------

    def _build_prompt_params(self, func_type: str, template: str, **kwargs) -> Dict[str, Any]:
        """构造 prompt 填充参数（各功能通用）"""
        p = {"template_content": template if template else "（无可用模板，请自行生成）"}

        # 系统自动推导 + 用户陈述 + 已确认记忆 + 缺失的分层上下文
        # （docs/204：四类必须可区分，冲突按"更新且更明确"消解）
        p["user_derived_context"] = self._build_trusted_user_context(**kwargs)

        if func_type == "qa":
            up = kwargs.get("user_profile", {})
            p["question"] = kwargs.get("question", "")
            p["user_profile"] = json.dumps(up, ensure_ascii=False) if isinstance(up, dict) else str(up)

        elif func_type == "diet_plan":
            up = kwargs.get("user_profile", {})
            p["user_profile"] = json.dumps(up, ensure_ascii=False) if isinstance(up, dict) else str(up)
            p["goal"] = kwargs.get("goal", "均衡饮食")
            allergies = up.get("allergies", []) if isinstance(up, dict) else []
            restrictions = up.get("dietary_restrictions", []) if isinstance(up, dict) else []
            p["restrictions"] = f"过敏: {allergies}; 忌口: {restrictions}"

        elif func_type == "food_recommend":
            ings = kwargs.get("ingredients", [])
            p["ingredients"] = "、".join(ings) if isinstance(ings, list) else str(ings)
            p["crowd_type"] = crowd_display_name(kwargs.get("crowd_type", "普通人"))
            p["goal"] = kwargs.get("goal", "健康饮食")

        elif func_type == "exercise":
            up = kwargs.get("user_profile", {})
            p["user_profile"] = json.dumps(up, ensure_ascii=False) if isinstance(up, dict) else str(up)
            p["goal"] = kwargs.get("goal", "保持健康")
            p["preferences"] = kwargs.get("preferences", "无")
            cd = kwargs.get("chronic_diseases", [])
            p["chronic_diseases"] = "、".join(cd) if isinstance(cd, list) and cd else "无"

        return p

    def _inject_fewshot(self, system_content: str, question: str, func_type: str) -> str:
        """从飞轮样本库召回相似历史优质回答，拼进 system message。

        实现收口到 ``flywheel.recall_for_injection``（与
        ``orchestrator._get_fewshot_context`` 共用同一入口：开关判断 /
        空库短路 / 召回 / **trace 留痕** 全在那一处维护）。
        本方法只负责拼装顺序与"绝不影响主链路"的兜底。

        ⚠️ 曾经这里自建实现但**不写 trace**，且注释误以为"library 内部会写" ——
        library 只在 ``RecallReport.trace_fields()`` 里返回字段，写 trace 是
        调用方的责任。漏写的后果：第 9 轮建立的 flywheel_* 指标里，
        A 层（生产主路径）的注入一条都统计不到。
        """
        try:
            from flywheel import recall_for_injection
            block = recall_for_injection(question, func_type=func_type)
            if block:
                return f"{block}\n\n{system_content}"
        except Exception as e:  # 飞轮是增益，不是依赖
            logger.debug("A层 few-shot 注入跳过：%s", e)
        return system_content

    # ============================================================
    # 用户健康上下文自动推导（注入大模型，用户无需在问题中重复说明）
    # ============================================================

    def _compute_user_derived_context(self, **kwargs) -> str:
        """根据用户已设置的身高/体重/年龄/性别/今日饮食/近期运动，
        自动推导：BMI 分类、每日热量需求(TDEE)、运动水平分级、今日饮食快照、近7日运动汇总。
        返回一段可直接拼入 prompt 的自然语言文本。

        实现已收口到 context.user_context.derive_user_context（见该模块注释）：
        复用 context.profile.compute_bmi 与 activity_factor_from_exercise，输出逐字不变。

        P2 长期记忆：追加"用户是谁"块（偏好/禁忌/习惯/目标）。
        本入口是 A（本地改写）/ C（云端生成）两条 prompt 路径的唯一公共点
        （_build_prompt_params），在此注入一处覆盖两路；取数被任何异常
        吞掉均返回空块（记忆是增益，不是依赖）。高性能 C_direct 快路径
        不经过 _build_prompt_params，天然不注入（演示要快）。
        """
        from context.user_context import derive_user_context
        text = derive_user_context(**kwargs)
        try:
            from memory import injection_block
            # V2.1：按本次问题检索相关记忆块（记忆少时内部自动退回全量注入）
            block = injection_block(kwargs.get("user_id"),
                                    question=kwargs.get("question", ""))
            if block:
                text = f"{text}\n{block}" if text else block
        except Exception as e:
            logger.debug("长期记忆注入跳过：%s", e)
        return text

    def _build_trusted_user_context(self, **kwargs) -> str:
        """四层可信度上下文（docs/204）：A 用户陈述 / B 已确认记忆 / C 推导 / D 缺失。

        失败时回退到 ``_compute_user_derived_context``（旧文本），保证主链路
        不因分层组件异常而中断。
        """
        try:
            from context.trust import build_router_context
            text = build_router_context(**kwargs)
            if text:
                return text
        except Exception as e:
            logger.debug("上下文可信度分层跳过：%s", e)
        return self._compute_user_derived_context(**kwargs)

    def _local_fallback(self, func_type: str, **kwargs) -> Any:
        """本地规则引擎兜底（A方案的最后一道防线）

        **必须留痕**（曾经缺失）：走到这里意味着本地 LLM 调用失败。
        如果不写标记，之后 route() 的 a_passed 分支会把 route 重新
        publish 成 ``A_template_local`` —— 一次"LLM 失败退兜底"在 trace 上
        看起来与"LLM 正常改写"完全一样，降级率指标永远接近 0。
        用独立字段而不是改 route 名，就是为了穿过那次覆盖。
        """
        try:
            from observability import add_trace_fields
            add_trace_fields(local_llm_degraded=1)
        except Exception:  # pragma: no cover - 观测不得影响兜底
            pass
        if not self._local_engine:
            return {} if func_type != "qa" else "（本地服务暂不可用）"

        try:
            if func_type == "diet_plan":
                return self._local_engine.fallback_diet_plan(
                    kwargs.get("user_profile", {}),
                    kwargs.get("goal", "")
                )
            elif func_type == "food_recommend":
                return self._local_engine.fallback_food_recommend(
                    kwargs.get("ingredients", []),
                    canonical_crowd(kwargs.get("crowd_type", "普通人")),
                    kwargs.get("goal", "健康饮食")
                )
            elif func_type == "exercise":
                return self._local_engine.fallback_exercise_advice(
                    kwargs.get("user_profile", {}),
                    kwargs.get("goal", ""),
                    kwargs.get("preferences", ""),
                    kwargs.get("chronic_diseases", [])
                )
            elif func_type == "qa":
                up = kwargs.get("health_snapshot") or {}
                return self._local_engine.answer_health_query(kwargs.get("question", ""), up)
        except Exception:
            logger.debug("本地引擎健康问答失败，返回不可用占位")
            pass

        return {} if func_type != "qa" else "（本地服务暂不可用）"

    # ============================================================
    # 本地大模型相关性校验（降低答非所问风险）
    # ============================================================

    def _apply_relevance_check(self, resp: Dict[str, Any], func_type: str,
                                result: Any, **kwargs) -> Dict[str, Any]:
        """对生成结果做本地大模型相关性校验，结果注入 resp['validation']['relevance']。
        - 开关由 settings.KB_LOCAL_RELEVANCE_CHECK 控制
        - 校验失败/异常均不阻断主流程，仅记录结果
        - 相关性过低时在 validation 中标注，前端可据此提示
        """
        if not self._relevance_check or not self._dedup_service:
            return resp

        user_question = self._build_user_question_for_relevance(func_type, **kwargs)
        if not user_question or len(user_question.strip()) < 2:
            return resp

        # 不在此处预截断：下游 check_relevance_with_local_llm 会按自己的预算做
        # 句子级截断。两处各自硬切（这里 [:600]、下游 [:500]）会让真正被校验的
        # 文本取决于截断顺序 —— 校验看到的既不是原文也不是任何一侧的完整预算。
        answer_text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)

        try:
            rel = self._dedup_service.check_relevance_with_local_llm(
                user_question, answer_text
            )
            val = resp.get("validation")
            if not isinstance(val, dict):
                val = {}
            val["relevance"] = rel
            resp["validation"] = val
            # 相关性低 → 记录告警日志便于排查（不改变返回结果）
            if isinstance(rel, dict) and not rel.get("relevant", True):
                logger.warning(
                    f"[相关性校验] func={func_type} 判定不相关 | "
                    f"conf={rel.get('confidence', 0)} | {rel.get('reason', '')[:100]}"
                )
        except Exception as e:
            logger.debug(f"[相关性校验异常，已忽略] {e}")
        return resp

    # ---------------- 高性能模式后台执行包装（异步化，主流程立即返回） ----------------

    def _ingest_c_result_async(self, func_type, result, trigger_route: str, kwargs: dict):
        """后台记录 C 方案指纹信号：失败不转向正式库写入"""
        try:
            self._ingest_c_result(func_type, result, trigger_route=trigger_route, **kwargs)
        except Exception as e:
            logger.debug(f"[C_direct后台入库失败，已忽略] {type(e).__name__}: {e}")

    def _apply_relevance_check_async(self, resp: Dict[str, Any], func_type: str,
                                     result: Any, kwargs: dict):
        """后台线程执行本地大模型相关性校验：失败只记日志，不影响主流程"""
        try:
            self._apply_relevance_check(resp, func_type, result, **kwargs)
        except Exception as e:
            logger.debug(f"[后台相关性校验失败，已忽略] {type(e).__name__}: {e}")

    def _build_user_question_for_relevance(self, func_type: str, **kwargs) -> str:
        """为相关性校验构造代表性用户问题（qa 取原文，其他功能由参数推导）"""
        if func_type == "qa":
            return kwargs.get("question", "")
        elif func_type == "diet_plan":
            up = kwargs.get("user_profile", {}) or {}
            return f"{crowd_display_name(up.get('crowd_type') or up.get('crowdType') or '')}人群BMI={up.get('bmi','')}的{kwargs.get('goal','')}一日饮食方案"
        elif func_type == "food_recommend":
            ings = kwargs.get("ingredients", []) or []
            return f"用{','.join(list(ings)[:3])}做{kwargs.get('goal','')}菜谱推荐"
        else:  # exercise
            up = kwargs.get("user_profile", {}) or {}
            chronic = "、".join(kwargs.get("chronic_diseases") or [])
            return f"{crowd_display_name(up.get('crowd_type') or up.get('crowdType') or '')}人群{kwargs.get('goal','')}{chronic}一周运动方案"

    # ============================================================
    # 知识库自增长闭环：C 方案结果 → 入库（主题重复则高性能模式整合）
    # ============================================================

    def _extract_crowd_and_goal(self, func_type: str, **kwargs) -> tuple:
        """从 kwargs 解析：(人群标签短名, 主诉方向/目标, 用户画像dict, BMI_id, BMI中文名)
        人群标签统一走 canonical_crowd 规范化：糖尿病患者→糖尿病、健身人群→健身、老年人→老年。
        兼容 crowd_type / crowdType 两种字段名（Python端/JAVA端）。"""
        up = {}
        crowd = "通用"
        goal = "保持健康"

        if func_type == "qa":
            up = kwargs.get("user_profile", {}) or {}
            crowd = canonical_crowd(up.get("crowd_type") or up.get("crowdType") or "通用")
            # question 可能带 orchestrator 拼的 [历史对话] 前缀，必须剥离 ——
            # 否则 goal（进模板标题）会变成"[历史对话]/用户: 你好…"（线上污染同源）
            goal = (self._clean_question(kwargs.get("question", "")))[:20] or "健康问答"
        elif func_type == "diet_plan":
            up = kwargs.get("user_profile", {}) or {}
            crowd = canonical_crowd(up.get("crowd_type") or up.get("crowdType") or "通用")
            goal = kwargs.get("goal", "") or "均衡饮食"
        elif func_type == "food_recommend":
            ings = kwargs.get("ingredients", []) or []
            crowd = canonical_crowd(kwargs.get("crowd_type", "通用"))
            goal = (kwargs.get("goal", "") or "健康饮食") + f"（食材:{','.join(list(ings)[:3])}）"
        elif func_type == "exercise":
            up = kwargs.get("user_profile", {}) or {}
            crowd = canonical_crowd(up.get("crowd_type") or up.get("crowdType") or "通用")
            goal = kwargs.get("goal", "") or "保持健康"

        # BMI 分类（委托唯一事实源，口径与知识库档位 id 一致；
        # 拿不到 BMI 时退回 normal —— 这是入库侧的既定兜底，不是猜分级）
        bmi_val = up.get("bmi") if isinstance(up, dict) else None
        bmi_id, bmi_cn = bmi_band_pair(bmi_val)
        bmi_id, bmi_cn = bmi_id or "normal", bmi_cn or "正常"

        return crowd, goal, up if isinstance(up, dict) else {}, bmi_id, bmi_cn

    @staticmethod
    def _clean_question(q: str) -> str:
        """剥离 orchestrator 拼进 question 的 [历史对话] 前缀，只留当前问题。

        背景（线上 17 条污染模板的根因）：orchestrator.chat 会把历史对话
        拼进 question 再往下传（``[历史对话]\\n…\\n[当前问题]\\n{message}``），
        而 C 方案自动入库直接用这个 question 构建模板 —— 模板的
        【用户问题】于是变成"[历史对话]/用户: 你好/助手: …"。
        """
        if not q:
            return ""
        q = str(q)
        if "[当前问题]" in q:
            q = q.split("[当前问题]", 1)[1]
        elif "[历史对话]" in q:
            q = q.rsplit("[历史对话]", 1)[1]
        return q.strip()

    @staticmethod
    def _is_substantive_question(q: str, min_len: int = 6) -> bool:
        """问题是否有实质内容 —— 防止"你好 / 对话开始 / ???"入库。

        判定两步（纯长度不够）：线上真实污染样本"你好，请介绍一下"
        去空白标点后仍有 8 字，纯长度关拦不住 ——
        1. 剥离寒暄/系统词后再看长度；
        2. 去空白标点后的长度 ≥ min_len。
        """
        if not q:
            return False
        s = re.sub(r"[\s\W_]+", "", str(q)).lower()
        for word in mode_router._GREETING_WORDS:
            s = s.replace(re.sub(r"[\s\W_]+", "", word).lower(), "")
        return len(s) >= min_len

    # 寒暄/系统词：出现在问题里不代表有实质内容（线上污染样本的共性）
    _GREETING_WORDS = ("你好", "您好", "喂", "在吗", "hi", "hello",
                       "请介绍一下", "介绍一下", "对话开始", "请问一下")

    def _build_ingest_doc(self, func_type: str, result: Any, **kwargs):
        """把 C 方案结果 → ChromaDB 的 (document, metadata_dict)。
        document 文本格式与 generate_kb_templates.py 保持一致，便于同库检索命中。
        target_crowd 等 metadata 统一使用 KB 长名（糖尿病患者/健身人群/老年人），保证 where 预过滤可命中。
        qa 类问题无实质内容时返回 None（调用方据此跳过入库）。
        """
        crowd, goal, up, bmi_id, bmi_cn = self._extract_crowd_and_goal(func_type, **kwargs)
        crowd_disp = crowd_display_name(crowd)     # 展示名：糖尿病患者
        crowd_kb = crowd_kb_name(crowd)            # KB 长名：糖尿病患者

        if func_type == "qa":
            question = self._clean_question(kwargs.get("question", ""))
            if not self._is_substantive_question(question):
                logger.info(f"[入库质检] 问题无实质内容，拒绝入库: {question[:40]!r}")
                return None
            answer = result if isinstance(result, str) else (
                result.get("answer", "") if isinstance(result, dict) else str(result)
            )
            title = f"问答模板｜{crowd_disp}｜BMI{bmi_cn}｜{goal[:16]}｜{question[:20]}"
            document = f"【标题】{title}\n【用户问题】{question}\n\n【专业回答】\n{answer}"
            category = "dietary_guideline" if crowd == "普通人" else "crowd_specific"
        elif func_type == "diet_plan":
            cal = result.get("total_calories", "") if isinstance(result, dict) else ""
            g = result.get("goal", goal) if isinstance(result, dict) else goal
            title = f"饮食方案｜{crowd_disp}｜BMI{bmi_cn}｜{g[:16]}｜{cal}kcal"
            daily_plan = json.dumps(result.get("daily_plan", {}), ensure_ascii=False, indent=2) if isinstance(result, dict) else ""
            nb = json.dumps(result.get("nutrition_breakdown", {}), ensure_ascii=False) if isinstance(result, dict) else ""
            tips = result.get("tips", []) if isinstance(result, dict) else []
            avoided = result.get("avoided_foods", []) if isinstance(result, dict) else []
            replaced = json.dumps(result.get("replaced_foods", []), ensure_ascii=False) if isinstance(result, dict) else "[]"
            document = (
                f"【标题】{title}\n"
                f"【目标】{g}（每日总热量 {cal}kcal）\n\n"
                f"【一日膳食方案】\n{daily_plan}\n\n"
                f"【三大营养素】{nb}\n\n"
                f"【人群专属建议】\n" + "\n".join(f"- {t}" for t in tips) + "\n\n"
                f"【禁忌食材】{','.join(avoided)}\n【替换方案】{replaced}"
            )
            category = "crowd_specific"
        elif func_type == "food_recommend":
            title = f"菜谱模板｜{crowd_disp}｜BMI{bmi_cn}｜{goal[:16]}"
            meals = result.get("meal_plan", []) if isinstance(result, dict) else []
            lines = []
            for m in meals:
                lines.append(
                    f"【{m.get('meal_type','')}】{m.get('name','')}\n"
                    f"  食材：{json.dumps(m.get('ingredients', []), ensure_ascii=False)}\n"
                    f"  做法：{m.get('cook_method','')}\n"
                    f"  热量{m.get('calories_estimate','')}kcal，蛋白质{m.get('protein_estimate','')}g，标签：{','.join(m.get('tags', []))}"
                )
            document = (
                f"【标题】{title}\n"
                f"【全日总览】总热量{result.get('total_calories','') if isinstance(result,dict) else ''}kcal，"
                f"蛋白质{result.get('total_protein','') if isinstance(result,dict) else ''}g\n\n"
                + "\n\n".join(lines) + "\n\n"
                + "【备餐与替代建议】\n"
                + "\n".join(f"- {t}" for t in (result.get("tips", []) if isinstance(result, dict) else [])) + "\n"
                + "【建议补充】" + ",".join(result.get("missing_ingredients", []) if isinstance(result, dict) else [])
            )
            category = "meal_guidance"
        else:  # exercise
            title = f"运动方案｜{crowd_disp}｜BMI{bmi_cn}｜{goal[:16]}"
            sched = result.get("weekly_schedule", []) if isinstance(result, dict) else []
            dl = []
            for d in sched:
                dl.append(
                    f"【{d.get('day','')}】{d.get('exercise_type','')}｜{d.get('duration','')}分钟｜强度{d.get('intensity','')}｜消耗{d.get('calories_burn_estimate','')}kcal\n"
                    f"  动作说明：{d.get('description','')}"
                )
            document = (
                f"【标题】{title}\n"
                f"【目标】{result.get('goal', goal) if isinstance(result,dict) else goal}\n"
                f"【本周总量】{result.get('weekly_total_minutes','') if isinstance(result,dict) else ''}分钟，"
                f"约消耗{result.get('weekly_total_calories','') if isinstance(result,dict) else ''}kcal\n\n"
                + "\n\n".join(dl) + "\n\n"
                + f"【热身】{result.get('warm_up','') if isinstance(result,dict) else ''}\n"
                + f"【放松】{result.get('cool_down','') if isinstance(result,dict) else ''}\n\n"
                + "【安全注意事项】\n"
                + "\n".join(f"- {p}" for p in (result.get("precautions", []) if isinstance(result, dict) else [])) + "\n\n"
                + f"【4周进阶计划】{result.get('progression_plan','') if isinstance(result,dict) else ''}"
            )
            category = "crowd_specific"

        card_id = f"live_c_{func_type}_{crowd}_{bmi_id}_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        metadata = {
            # 用户要求的核心标注（方便召回时快速过滤）——人群统一用 KB 长名
            "template_type": "ai_template",
            "func_type": func_type,
            "target_crowd": crowd_kb,
            "crowd": crowd_kb,
            "group": crowd_kb,
            "bmi_id": bmi_id,
            "bmi_cn": bmi_cn,
            "direction": goal[:40],

            # 兼容原有字段
            "category": category,
            "source": f"用户对话C方案_{func_type}",
            "topic": f"{crowd_kb}-BMI{bmi_cn}-{goal[:30]}",
            "source_channel": "live_c_ingest_v1",
            "source_type": "vector_kb",
            "is_official_guide": "False",
            "version": "1.0",
            "ingest_time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "card_id": card_id,
        }
        metadata = {k: v for k, v in metadata.items() if v is not None and str(v) != ""}
        return document, metadata, card_id

    def _build_match_query(self, func_type: str, **kwargs) -> str:
        """构造相似度查询 query（用于判定是否主题重复）

        qa 类必须先剥离 [历史对话] 前缀：orchestrator 会把历史拼进 question，
        直接用会让去重查询与模板的【用户问题】对不上（也是入库污染的源头）。
        """
        if func_type == "qa":
            return self._clean_question(kwargs.get("question", ""))
        elif func_type == "diet_plan":
            up = kwargs.get("user_profile", {}) or {}
            return f"{crowd_display_name(up.get('crowd_type') or up.get('crowdType') or '')} {kwargs.get('goal','')} 一日膳食方案 BMI={up.get('bmi','')}"
        elif func_type == "food_recommend":
            ings = kwargs.get("ingredients", []) or []
            return f"{crowd_display_name(kwargs.get('crowd_type',''))} {kwargs.get('goal','')} 食材菜谱推荐 {' '.join(list(ings)[:3])}"
        else:  # exercise
            up = kwargs.get("user_profile", {}) or {}
            chronic = " ".join(kwargs.get("chronic_diseases") or [])
            return f"{crowd_display_name(up.get('crowd_type') or up.get('crowdType') or '')} {kwargs.get('goal','')} {chronic} 一周运动方案"

    def _merge_with_cloud(self, func_type, old_content, new_result, **kwargs) -> str:
        """主题重复时：调用云端（高性能模式）把旧模板内容和新结果合并成更优质的一条。
        返回新的 document 字符串（直接入库，不再走 _build_ingest_doc 的结构化构造）。"""
        new_json_or_str = new_result if isinstance(new_result, str) else json.dumps(new_result, ensure_ascii=False, indent=2)
        crowd, goal, _, bmi_id, bmi_cn = self._extract_crowd_and_goal(func_type, **kwargs)
        msgs = [
            {"role": "system", "content": (
                "你是知识库编审专家。现在知识库中已经存在一条相似主题的模板，用户又调用云端API生成了一条新结果。"
                "请把两者合并去重，整合成一条更全面、更权威的模板："
                "1) 保留两者的优点和差异化信息；删除重复内容；"
                "2) 结构化内容按更合理的顺序重排（如饮食方案按餐次顺序、运动方案按周一到周日）；"
                "3) 冲突的数据（如热量值不一致）取新结果优先，保留旧值作备选并加注释；"
                "4) 最终输出保持与源文档相同的【标题】+正文格式，不要改变标题结构；"
                "5) 标题里追加「[整合版]」字样；"
                "6) QA 场景：把两个回答合并成要点更全的一个回答，问题只保留最贴合用户实际的版本。"
                "直接输出纯文本正文，不要JSON包裹，不要markdown标记。"
            )},
            {"role": "user", "content": (
                f"【功能】{func_type} | 人群:{crowd} | BMI:{bmi_cn}({bmi_id}) | 主诉:{goal}\n\n"
                "【库内旧模板】\n"
                f"{old_content}\n\n"
                "【新生成的云端结果】\n"
                f"{new_json_or_str}\n\n"
                "请按要求合并为1条更优质的模板文本（【标题】……开头）："
            )},
        ]
        # 强制云端模式（mode 参数本次调用局部生效，不修改共享 _mode，避免并发串台）
        try:
            merged = self._llm.chat(msgs, max_retries=1, mode="cloud") or ""
        except Exception as e:
            logger.debug(f"[云端整合] 失败: {e}")
            # 整合失败就直接把两者拼接作为 fallback
            merged = (
                f"[整合失败·双份保留]\n======== 旧模板 ========\n{old_content}\n"
                f"\n======== 新结果 ========\n{new_json_or_str}"
            )

        # 补上 [整合版] 标题（如果模型没加）
        if "[整合版]" not in merged and merged.startswith("【标题】"):
            merged = merged.replace("【标题】", "【标题】[整合版] ", 1)
        return merged

    def _is_same_topic(self, top, func_type: str, crowd_kb: str, bmi_id: str) -> bool:
        """结构化判定命中模板与当前请求是否同一主题：
        仅当 func_type、人群（KB长名）、BMI 档位全部一致时才视为同主题，
        避免不同功能/不同人群/不同BMI档位被误判为重复。"""
        meta = top.get("metadata") or {}
        if not isinstance(meta, dict):
            return False
        if meta.get("func_type") and meta.get("func_type") != func_type:
            return False
        if crowd_kb and meta.get("target_crowd") and meta.get("target_crowd") != crowd_kb:
            return False
        if bmi_id and meta.get("bmi_id") and meta.get("bmi_id") != bmi_id:
            return False
        return True

    def _ingest_c_result(self, func_type, result, trigger_route: str, **kwargs):
        """Observe generated results without promoting them to shared evidence/templates.

        Only a fingerprint is persisted. Patient queries/profiles and generated text
        stay out of this ledger; source-backed expansion uses reviewed batch files.
        A staging failure must never fall back to live semantic merge/ingestion.
        """
        if not self._auto_ingest:
            return {"action": "skipped", "ingested": False}
        from kb_forge.improvement import ImprovementStore
        return ImprovementStore().record_generation(func_type, result, trigger_route)

    def _ingest_c_result_legacy(self, func_type, result, trigger_route: str, **kwargs):
        """历史去重入库实现；自动增长入口不再调用此方法"""
        # 1) 空结果不入库
        if result is None:
            return
        if isinstance(result, str) and len(result.strip()) < 20:
            return
        if isinstance(result, dict) and not result:
            return

        # 2) 查询是否有同主题模板
        query = self._build_match_query(func_type, **kwargs)
        if not query or len(query.strip()) < 3:
            return
        try:
            # 去重查询限定 kb_templates 集合（新生成结果只与模板库比对同主题）
            hits = self._retriever.search(query, top_k=1, collections=["kb_templates"])
        except Exception as e:
            logger.debug(f"[去重查询失败] {e}")
            hits = []

        top = hits[0] if hits else None

        # 3) 构造新文档 / 或与旧模板整合
        is_dup = False
        if top:
            crowd, _, _, bmi_id, _ = self._extract_crowd_and_goal(func_type, **kwargs)
            kb_crowd = crowd_kb_name(crowd)
            is_dup = (self._is_same_topic(top, func_type, kb_crowd, bmi_id)
                      and top.get("similarity", 0) >= self.DUP_SIMILARITY_THRESHOLD)

        if is_dup:
            old_content = top.get("content", "")
            merged_doc = self._merge_with_cloud(func_type, old_content, result, **kwargs)
            old_meta = dict(top.get("metadata", {}) or {})
            old_meta.update({
                "template_type": "ai_template",
                "func_type": old_meta.get("func_type") or func_type,
                "merged_from": json.dumps([{
                    "reason": "duplicate_topic_merge",
                    "trigger_route": trigger_route,
                    "merge_time": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "old_similarity": round(float(top.get("similarity", 0)), 3),
                }], ensure_ascii=False),
                "ingest_time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "version": str(float(old_meta.get("version", "1.0") or "1.0") + 0.1),
                "source": old_meta.get("source", "") + f"+merged_with_{trigger_route}",
            })
            old_meta = {k: v for k, v in old_meta.items() if v is not None and str(v) != ""}
            new_id = f"live_merge_{func_type}_{int(time.time())}_{uuid.uuid4().hex[:6]}"
            documents, metadatas, ids = [merged_doc], [old_meta], [new_id]
        else:
            built = self._build_ingest_doc(func_type, result, **kwargs)
            if built is None:
                # 入库质检拒绝（如 qa 问题无实质内容）—— 见 _build_ingest_doc
                return {"action": "skipped", "id": "", "similarity": 0}
            doc, meta, cid = built
            documents, metadatas, ids = [doc], [meta], [cid]

        # 4) 入库
        try:
            self._retriever.add(documents=documents, metadatas=metadatas, ids=ids)
            logger.info(
                f"[知识库增长] {trigger_route} → {func_type} "
                f"{'[整合]' if documents[0].startswith('【标题】[整合版]') or '[整合版]' in documents[0] else '[新增]'} "
                f"ID={ids[0]}"
            )
        except Exception as e:
            logger.debug(f"[C方案入库失败] {e}")


# 全局单例
mode_router = ModeRouter()
