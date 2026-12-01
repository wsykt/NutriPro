# -*- coding: utf-8 -*-
"""主动式触达规则引擎（P3-P2）。

设计原则
--------
1. **规则优先（原理④）**：主动提醒是推送渠道，容错为零——
   模板化、确定性、可测试，不交给模型自由发挥（错误的推送正是回滚门
   要防的东西）。规则命中条件全部来自用户真实数据。
2. **不打扰**：命中 ≠ 发。还要过三关：opt-in（store）、频控 + 去重（store）、
   回滚门（generations）。任何一关失败只是"这条不发"，绝不重试轰炸。
3. **数据经工具回拉（P1）**：数据源是 Java 的内部工具端点
   （``agent/data_tools``，X-Internal-Token 保护）——不再是直读 health.db 文件。
   工具不可用时**评估整体跳过**（宁可这轮不推，不可用脏数据乱推）。

规则（MVP 两条，均为真实可命中的条件）
------------------------------------
- ``exercise_gap``：最近一次运动距今 ≥ 3 天（且历史上至少有过运动记录）
  → "该运动了"提醒（按 gap 长短与人群定制话术）。
- ``lunch_carb_streak``：最近一次午餐在近 2 天内，且连续 ≥2 天
  午餐碳水供能比 ≥55% → "午餐碳水偏高"提醒（带真实占比数字）。
- ``today_no_record``：当天到了设定小时（默认 20:00）仍没有饮食记录
  → "今天还没有饮食记录"（记录事实，不说"你没吃"）。

判定口径说明：
- 碳水供能比 = 碳水克数 × 4 ÷ 总热量；这是营养学通用口径，不是拍脑袋数字。
- "连续 N 天"按**有午餐记录的日期**连续计算（跳过没记录的天，
  因为没记录 ≠ 没吃，不可臆断）。
"""

import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from config.settings import settings
from proactive.store import ProactiveStore, proactive_store

logger = logging.getLogger(__name__)

# ---- 规则参数（全部为显式常量，便于评审与调参）----
EXERCISE_GAP_DAYS = 3            # 普通人群：连续几天没运动才提醒
LUNCH_CARB_RATIO_THRESHOLD = 55  # 午餐碳水供能比阈值（%）
LUNCH_CARB_STREAK_DAYS = 2       # 连续几天偏高才提醒
LUNCH_RECENT_WINDOW_DAYS = 2     # 最近一次午餐必须在近几天内，否则视为陈旧数据不评

RULE_EXERCISE_GAP = "exercise_gap"
RULE_LUNCH_CARB_STREAK = "lunch_carb_streak"
RULE_TODAY_NO_RECORD = "today_no_record"

# 行为提醒：当天这个小时之后才检查"还没记录"，避免早上刚起床就催。
NO_RECORD_CHECK_HOUR = int(getattr(settings, "PROACTIVE_NO_RECORD_HOUR", 20))

# 人群 → 建议后缀（一句话，随规则话术拼接）
_CROWD_TIPS = {
    "糖尿病": "餐后 30 分钟散步对血糖更友好。",
    "孕妇": "建议选择散步、孕妇瑜伽等温和项目。",
    "老年": "太极、散步等低强度项目更合适。",
    "青少年": "篮球、跳绳等有趣的项目更容易坚持。",
    "健身": "力量训练与有氧交替安排效果更好。",
}


@dataclass
class ProactiveCandidate:
    """一条待交付的提醒候选（尚未过门、尚未落交付记录）。"""
    rule_id: str
    title: str
    content: str
    severity: str = "info"
    meta: Dict[str, Any] = field(default_factory=dict)


# ----------------------------------------------------------------------
# 数据读取（经 data_tools：AI 按需向 Java 拉，见 agent/data_tools.py）
# ----------------------------------------------------------------------

class ProactiveEngine:
    """规则引擎 + 三件套编排（opt-in → 频控/去重 → 回滚门）。"""

    def __init__(self, store: Optional[ProactiveStore] = None,
                 generation_recorder=None, data_provider=None):
        self.store = store or proactive_store
        if generation_recorder is None:
            from generations.store import record_generation
            generation_recorder = record_generation
        self._record_generation = generation_recorder
        # P1 工具回拉：可注入（测试用假 provider）；默认走真实数据工具。
        if data_provider is None:
            from agent import data_tools as data_provider
        self.data = data_provider

    # ------------------------------------------------------------------
    # 数据读取
    # ------------------------------------------------------------------
    def _get_crowd(self, user_id: Any) -> str:
        profile = self.data.user_profile(user_id) or {}
        return str(profile.get("crowd_type") or "").strip()

    def _exercise_gap_days(self, user_id: Any, today: date) -> Optional[int]:
        """距最近一次已通过（approved）运动的自然日天数；无记录返回 None。

        取 180 天窗口：要能覆盖"几个月没运动"这类长 gap（话术按整月表达）。
        """
        data = self.data.exercise_recent(user_id, days=180) or {}
        latest: Optional[date] = None
        for r in data.get("records") or []:
            if str(r.get("status") or "") != "approved":
                continue
            d = self._safe_date(str(r.get("record_date") or "")[:10])
            if d is None:
                continue
            if latest is None or d > latest:
                latest = d
        if latest is None:
            return None
        return (today - latest).days

    def _recent_lunches(self, user_id: Any, limit: int) -> List[Dict[str, Any]]:
        """最近 N 个"有午餐记录的日期"的营养汇总（按日期倒序）。

        口径与旧 SQL 一致：同日多顿午餐相加聚合，再取最近 N 天。
        """
        data = self.data.diet_recent(user_id, days=7) or {}
        by_date: Dict[str, Dict[str, float]] = {}
        for m in data.get("meals") or []:
            if str(m.get("meal_type") or "").strip() != "午餐":
                continue
            d = str(m.get("eat_date") or "")[:10]
            if not d:
                continue
            agg = by_date.setdefault(d, {"kcal": 0.0, "carb": 0.0})
            agg["kcal"] += self._num(m.get("kcal"))
            agg["carb"] += self._num(m.get("carb_g"))
        out = []
        for d in sorted(by_date.keys(), reverse=True)[:limit]:
            kcal = by_date[d]["kcal"]
            carb = by_date[d]["carb"]
            if kcal <= 0:
                continue
            out.append({
                "date": d,
                "kcal": round(kcal, 1),
                "carb": round(carb, 1),
                "carb_ratio": round(carb * 4 / kcal * 100, 1),
            })
        return out

    def _has_diet_today(self, user_id: Any, today: date) -> Optional[bool]:
        """今天是否有饮食记录。工具失败返回 None（不下"没记录"结论）。"""
        data = self.data.diet_recent(user_id, days=1)
        if not isinstance(data, dict) or not isinstance(data.get("meals"), list):
            return None
        return any(
            str(m.get("eat_date") or "")[:10] == today.isoformat()
            for m in data["meals"]
        )

    @staticmethod
    def _num(v: Any) -> float:
        try:
            return float(v or 0)
        except (TypeError, ValueError):
            return 0.0

    # ------------------------------------------------------------------
    # 规则判定（纯函数式：给定数据 → 候选列表，便于单测）
    # ------------------------------------------------------------------
    def evaluate_rules(self, user_id: Any,
                       today: Optional[date] = None,
                       now: Optional[datetime] = None) -> List[ProactiveCandidate]:
        now = now or datetime.now()
        today = today or now.date()
        candidates: List[ProactiveCandidate] = []
        try:
            crowd = self._get_crowd(user_id)
            tip = _CROWD_TIPS.get(crowd, "")

            # ---- 规则 1：运动间隙 ----
            gap = self._exercise_gap_days(user_id, today)
            if gap is not None and gap >= EXERCISE_GAP_DAYS:
                if gap < 14:
                    body = (f"您已 {gap} 天没有运动记录，"
                            f"今天安排 20 分钟快走怎么样？")
                elif gap < 30:
                    body = (f"距上次运动已 {gap} 天，"
                            f"从一次轻松的 15 分钟散步重新开始吧。")
                else:
                    months = max(1, gap // 30)
                    body = (f"距上次运动已超过 {months} 个月，"
                            f"从一次轻松的 15 分钟散步重新开始吧。")
                candidates.append(ProactiveCandidate(
                    rule_id=RULE_EXERCISE_GAP,
                    title="运动提醒",
                    content=f"【运动提醒】{body}{tip}",
                    severity="info",
                    meta={"gap_days": gap, "crowd": crowd},
                ))

            # ---- 规则 2：连续高碳水午餐 ----
            lunches = self._recent_lunches(
                user_id, LUNCH_CARB_STREAK_DAYS)
            if len(lunches) >= LUNCH_CARB_STREAK_DAYS:
                latest = lunches[0]
                latest_dt = self._safe_date(latest["date"])
                # 只认"今天及过去"的最近午餐：Java 侧时钟偏差可能产出未来
                # 日期的记录，(today - latest_dt).days 为负时旧判断也成立，
                # 会凑出假 streak（P3-1）。
                recent_ok = (latest_dt is not None
                             and 0 <= (today - latest_dt).days
                             <= LUNCH_RECENT_WINDOW_DAYS)
                streak_all_high = all(
                    l["carb_ratio"] >= LUNCH_CARB_RATIO_THRESHOLD
                    for l in lunches)
                if recent_ok and streak_all_high:
                    days = len(lunches)
                    # 文案口径：_recent_lunches 取的是"最近 N 个有午餐记录的
                    # 日期"（跳过无记录日是有意设计，见 docstring），对用户
                    # 说"最近 N 次"才是如实表述（P2-4）。
                    body = (f"最近 {days} 次午餐碳水占比偏高"
                            f"（最近一天 {latest['carb_ratio']}%），"
                            f"建议把部分米饭换成杂粮或加一份蔬菜，餐后散步 10 分钟。")
                    candidates.append(ProactiveCandidate(
                        rule_id=RULE_LUNCH_CARB_STREAK,
                        title="饮食提醒",
                        content=f"【饮食提醒】{body}{tip}",
                        severity="warn",
                        meta={"days": days, "latest_ratio": latest["carb_ratio"],
                              "crowd": crowd},
                    ))

            # ---- 规则 3：今天还没有饮食记录 ----
            # 只对"当天"生效；回看历史日期时不补发，避免补数据测试被误触。
            if today == now.date() and now.hour >= NO_RECORD_CHECK_HOUR:
                has_diet = self._has_diet_today(user_id, today)
                if has_diet is False:
                    candidates.append(ProactiveCandidate(
                        rule_id=RULE_TODAY_NO_RECORD,
                        title="记录提醒",
                        content=(
                            "【记录提醒】今天还没有饮食记录。"
                            "花一分钟记一下，才能看清今天的摄入；未记录不等于没吃。"
                        ),
                        severity="info",
                        meta={"date": today.isoformat(), "crowd": crowd},
                    ))
        except Exception as e:
            # 工具不可用/数据异常 → 本轮整体跳过（宁可少推，不可乱推）
            logger.warning("主动式评估跳过（数据工具异常）：%s", e)
            return []
        return candidates

    @staticmethod
    def _safe_date(s: str) -> Optional[date]:
        try:
            return date.fromisoformat(s)
        except (TypeError, ValueError):
            return None

    # ------------------------------------------------------------------
    # 交付编排：opt-in → 评估冷却 → 去重 → 频控 → 过回滚门
    # ------------------------------------------------------------------
    def deliver_candidates(self, user_id: Any,
                           candidates: List[ProactiveCandidate],
                           today: Optional[date] = None) -> List[Dict[str, Any]]:
        """把候选过三件套后落库交付；返回本次**新交付**的提醒。"""
        today = today or date.today()
        newly = []
        for c in candidates:
            # 用户明确关闭的提醒类型不再推送（落库，重启后仍生效）
            if not self.store.is_rule_enabled(user_id, c.rule_id):
                logger.debug("主动式规则已关闭：user=%s rule=%s", user_id, c.rule_id)
                continue

            # 同一提醒在同一天绝不重复推送（含已 dismiss 的记录）
            if self.store.delivered_on_date(user_id, c.rule_id, today.isoformat()):
                logger.debug("主动式当日去重跳过：user=%s rule=%s", user_id, c.rule_id)
                continue

            # 去重：同一规则在窗口内不重复触达（含已 dismiss/recall 的）
            last = self.store.last_delivery_for_rule(user_id, c.rule_id)
            if last and self._within_hours(last.get("delivered_at"),
                                           settings.PROACTIVE_DEDUP_HOURS):
                logger.debug("主动式去重跳过：user=%s rule=%s", user_id, c.rule_id)
                continue

            # 频控：今日已达上限则停止（按 00:00 起算）
            day_start = datetime.combine(today, datetime.min.time()).isoformat(
                timespec="seconds")
            if self.store.count_delivered_since(user_id, day_start) >= \
                    max(1, settings.PROACTIVE_FREQ_CAP):
                logger.info("主动式频控触顶：user=%s 达到每日上限", user_id)
                break

            # 过回滚门（P3-P0）：先落 generation，再记交付
            gen = self._record_generation(
                "proactive_notification", c.content,
                user_id=user_id,
                prompt_version="proactive_rule_v1",
                meta={"rule_id": c.rule_id, "title": c.title,
                      "severity": c.severity, **c.meta},
            )
            try:
                delivery = self.store.record_delivery(
                    user_id=user_id, rule_id=c.rule_id,
                    generation_id=gen["generation_id"], content=c.content,
                    meta={"title": c.title, "severity": c.severity, **c.meta},
                )
            except sqlite3.IntegrityError:
                # 并发下另一请求已交付同一规则（部分唯一索引兜底，见
                # store.idx_pd_live）：静默跳过该条——不重复打扰、不报错。
                # generation 已落但无交付行即不会展示，无副作用。
                logger.debug("主动式并发去重跳过：user=%s rule=%s",
                             user_id, c.rule_id)
                continue
            newly.append(self._to_notification(delivery))
        return newly

    @staticmethod
    def _within_hours(ts: Optional[str], hours: int) -> bool:
        if not ts:
            return False
        try:
            return datetime.now() - datetime.fromisoformat(str(ts)) < \
                timedelta(hours=max(0, hours))
        except ValueError:
            return False

    # ------------------------------------------------------------------
    # 对外主入口：拉取（含按需评估）
    # ------------------------------------------------------------------
    def notifications_payload(self, user_id: Any,
                              force: bool = False) -> Dict[str, Any]:
        """返回给前端的完整载荷：开关态 + 当前可见提醒列表。

        force=True 跳过评估冷却（运营手动刷新 / 测试用）。
        """
        enabled = bool(getattr(settings, "PROACTIVE_ENABLED", True))
        opt_in_required = bool(getattr(settings, "PROACTIVE_OPT_IN_REQUIRED", True))
        state = self.store.get_state(user_id)
        opt_in = state["opt_in"]
        payload: Dict[str, Any] = {
            "enabled": enabled,
            "opt_in_required": opt_in_required,
            "opt_in": opt_in,
            "evaluated": False,
            "notifications": [],
        }
        if not enabled:
            return payload
        if opt_in_required and not opt_in:
            return payload

        # 按需评估（冷却内不重复扫库；force 为运营/测试排除项）
        cooldown = int(getattr(settings, "PROACTIVE_EVAL_COOLDOWN_MIN", 30))
        if force or self.store.can_evaluate(user_id, cooldown):
            try:
                candidates = self.evaluate_rules(user_id)
                self.deliver_candidates(user_id, candidates)
                payload["evaluated"] = True
            except Exception as e:  # 评估故障不阻塞拉取（宁可少推，不可报错）
                logger.warning("主动式评估失败（跳过本轮）：%s", e)
            finally:
                self.store.mark_evaluated(user_id)

        payload["notifications"] = self.visible_notifications(user_id)
        return payload

    def visible_notifications(self, user_id: Any) -> List[Dict[str, Any]]:
        """当前横幅可见：store 内 delivered + TTL 内 + 回滚门仍 active。"""
        from generations.store import generation_store
        ttl = int(getattr(settings, "PROACTIVE_NOTIFICATION_TTL_HOURS", 24))
        out = []
        for d in self.store.pending_deliveries(user_id, ttl):
            try:
                if not generation_store.is_active(d["generation_id"]):
                    continue
            except Exception:
                logger.debug("主动提醒：generation 活性检查失败，跳过该条")
                continue
            out.append(self._to_notification(d))
        return out

    @staticmethod
    def _to_notification(delivery: Dict[str, Any]) -> Dict[str, Any]:
        meta = delivery.get("meta") or {}
        return {
            "notification_id": delivery["generation_id"],
            "rule_id": delivery.get("rule_id"),
            "title": meta.get("title") or "健康提醒",
            "content": delivery.get("content") or "",
            "severity": meta.get("severity") or "info",
            "delivered_at": delivery.get("delivered_at"),
            "actions": ["dismiss", "recall"],
        }


# 单例（路由使用；测试用 ProactiveEngine(...) 构造隔离实例）
proactive_engine = ProactiveEngine()
