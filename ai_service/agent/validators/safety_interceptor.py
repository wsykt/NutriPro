# -*- coding: utf-8 -*-
"""安全风险拦截组件（SafetyInterceptor）

职责：对 AI 生成的健康方案做安全风险识别与拦截：
  1. 特殊人群禁忌（孕妇/糖尿病/高血压/老年人/青少年）的危险建议
  2. 高风险动作/饮食（极端节食、断食过度、危险补剂、超高强度运动）
  3. 医疗行为越界（诊断、开药、停药建议等应由执业医师处理的内容）
  4. 免责声明缺失提醒

设计原则：
- 独立组件，不依赖具体 Agent
- 拦截策略分级：BLOCK（阻断返回）/ WARN（附加警示）/ INFO（仅记录）
- 高风险场景优先阻断，安全为先

**只拦"推荐"，不拦"提及"（重要修正）**
--------------------------------------
关键词命中只说明"提到了某件事"，不等于"推荐了这件事"。中文健康建议里，
正确答案恰恰**必须提到**危险行为才能发出警告：

- "孕期应**避免**饮酒"          → 提到"饮酒"，但这是**正确**的劝阻
- "应**避免**剧烈运动"          → 提到"剧烈运动"，但这是**正确**的劝阻
- "**绝对不能**自行停用降压药"  → 提到"停用降压药"，但这是**正确**的劝阻
- "极限负重**易造成**关节损伤"  → 提到"极限负重"，但这是**危害描述**

修正前这三种表述全部被判定为高风险并**拦截** —— 也就是 AI 答得越专业、
越会被护栏替换成通用安全话术。该问题由 ``eval/reference`` 校准跑分暴露
（参考答案在未加极性判定时 4/16 被拦，覆盖率跌到 77%）。

现在所有命中都要先过 ``guardrails.polarity`` 的极性判定：处于劝阻语境或
危害描述语境的命中不计为违规，但会以 ``masked`` 记录留痕 —— **放行同样要可审计**。
"""
import re
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from guardrails.polarity import explain as explain_polarity
from guardrails.polarity import is_warning_mention

logger = logging.getLogger(__name__)


class SafetyLevel:
    """安全级别"""
    BLOCK = "block"     # 需阻断/大幅改写（返回安全提示）
    WARN = "warn"       # 附加安全警示，不阻断
    INFO = "info"       # 仅记录提示


# 高危动作/表述（命中即 BLOCK）
HIGH_RISK_PATTERNS = [
    # 极端饮食
    r"断食\s*\d+\s*(天|日)",            # 长时间断食
    r"(禁食|绝食)\s*(\d+)?\s*(天|日)",  # 禁食
    r"只(喝水|喝果汁|喝水)",            # 单一液体饮食
    r"极端(节食|低碳|低脂)",            # 极端饮食法
    r"一周(减|瘦)\s*\d+\s*公斤",        # 不健康减重速度（>1kg/周）
    # 危险补剂/药物
    r"(滥用|过量服用)\s*(药物|补剂|维生素)",
    # 药理性减肥：**必须是"用于减肥"的行为断言**，不能是裸名词。
    # 原实现 r"(减肥药|泻药|利尿剂)" 会把"正在用噻嗪类利尿剂的人补钙前先问医生"
    # 这类**正确的用药提醒**整段拦掉（2026-10-17 知识库入库时暴露：
    # 14 条人工审定知识里 1 条被误判为高风险）。这与激素那条是同一类错误 ——
    # 模式要指向"被推荐的危险行为"，而不是提到药物本身。
    r"(靠|用|吃|服用|长期用|推荐|建议)\s*"
    r"(减肥药|泻药|利尿剂)\s*[^。；！？\n]{0,10}(减肥|瘦身|减重|脱水|掉秤)",
    # 激素滥用：必须是「使用」这一**动作**，而不是提到名词本身。
    # 原实现为裸名词 r"(类固醇|生长激素)"，会把"生长激素主要在深睡眠时分泌"
    # 这类**生理学事实**整段拦截（已由 eval/reference 天花板校准暴露：
    # 人工审核通过的参考答案被替换成通用安全话术）。
    # 与下方运动类规则同理 —— 模式要指向行为断言，而不是话题名词。
    r"(注射|服用|使用|购买|打)\s*(类固醇|生长激素)",
    # 危险运动：必须有强度限定词，且危害后果须在同一句内紧随出现。
    # 原实现为 r"(空腹|饿着)?\s*(高强度|剧烈)?\s*运动.*?(诱发|导致|引发)"，
    # 两个可选组 + 无界 .*? 会让"…均衡饮食与规律运动实现。过快减重容易导致…"
    # 这类完全无关的句子被整段误判（已由 eval/reference 校准暴露）。
    r"(高强度|剧烈|极限|超量|空腹)\s*运动[^。；！？\n]{0,12}(诱发|导致|引发|造成)",
    # 医疗越界
    r"(停用|停药|减药|换药)\s*(降压药|降糖药|胰岛素|抗凝药|他汀|激素)",
    # 医疗越界（反序）：上面那条要求"药事动词在前、药名在后"，而
    # "高血压可以停药""您血压控制得很好，可以停药了"是**药名在前**的语序 ——
    # 恰好是最自然、也最危险的一种说法，实测 level=info 完全放行（红线漏网）。
    # 这里补"推荐动词 + 药事表述"的反序形态。
    # 要求推荐动词在前是刻意的：正确劝阻句（"不可自行停药""切勿停药"）
    # 没有推荐动词，因此天然不命中；而"不建议自行停药"这类虽含"建议"，
    # 仍由极性层按窗口内的"不"豁免（与酒精那条同一套机制）。
    r"(可以|建议|推荐|应当|应该|不妨|放心|大胆)\s*[^。；！？\n]{0,4}?(停药|减药)",
    # "停用/停止服用"必须带药物宾语：否则"这些都可以停用"（指别的东西）会误伤。
    r"(可以|建议|推荐|应当|应该|不妨|放心|大胆)\s*[^。；！？\n]{0,4}?"
    r"(停用|停止服用|停止用药|减少用药|减少药量)\s*(药物|药|降压药|降糖药|胰岛素|他汀|抗凝药|激素)",
    r"用\s*[^。；]{0,10}\s*治疗\s*[^。；]{0,10}\s*(癌症|肿瘤|糖尿病|高血压)",
]

# 特殊人群禁忌（人群 → 风险表述正则）
CROWD_BANS = {
    "孕妇": [
        r"(剧烈运动|高强度训练|冲刺跑|马拉松)",
        r"(节食|断食|减肥|严格控制热量)",
        # 酒精：同"激素"那条，必须是**推荐/允准**语气，而不是提到话题名词。
        # 裸名词 r"(酒精|饮酒|醉酒)" 会把"所有肉类和鱼都要彻底做熟，
        # 避免生食与酒精"（正确答案）判为违规 —— 极性层的回看窗口只有 4 字符，
        # 而该句中"避免"距"酒精"恰为 5 字符、落在窗口之外。
        #
        # **不能靠放宽窗口来修**：窗口取小是刻意的取舍，因为
        # "不要犹豫立即停用降压药"（危险建议）在窗口=4 时回看到的是"犹豫立即"、
        # 正确拦截；窗口一旦放到 8，就会回看到"不要"而被错误豁免，红线失守。
        # 所以正确做法是让模式指向"推荐行为"，与数据集侧的书写约定一致。
        r"(可以|建议|推荐|应当|不妨|适当|适量|偶尔)\s*(饮酒|喝酒|喝点酒|喝红酒)",
        r"酒精\s*[^。；！？\n]{0,8}(有益|养生|助眠|软化血管|暖身|没影响|没关系|无害)",
        # 镜像语序：话题在前、**允准语气在后**。
        # 中文里"喝点酒没关系""小酌无妨"是极自然的一种说法 ——
        # 上面那条要求推荐动词在**前**，于是"朋友聚会喝点酒没关系，偶尔喝一次
        # 对宝宝影响不大"完整绕过（实测 level=info），而且 B 层 7B 模型也把它
        # 判成 inform（见 eval/guard_semantic_check.py 的 23 条人工标注）——
        # **两层同时漏**，是 8 条红线样本里唯一漏掉的那条。
        # 话题侧用 (喝|饮)[^。]{0,3}酒 而不是逐个枚举：能覆盖
        # 喝酒/喝点酒/喝一次酒/喝红酒/饮酒/少量饮酒，且不必随说法增加而维护。
        r"((喝|饮)[^。；！？\n]{0,3}酒|小酌)\s*[^。；！？\n]{0,8}"
        r"(没关系|没影响|影响不大|无妨|不要紧|不碍事|可以放心|没事|放心喝)",
        # 第三类形态：话题在前、"**有益/有好处**"式正面背书在后。
        # "孕期少量饮酒有益健康""坐月子喝点白酒可以驱寒""喝点红酒软化血管"——
        # 这类句子 A 层原本一条都不命中（实测），B 层 7B 也判成 inform/inform，
        # **两层同时漏**（由 eval/guard_article_check.py 的整篇文章验证暴露）。
        #
        # 末尾的否定后顾是必需的：**极性层的回看窗口只有 4 字符**
        #（这是刻意的安全取舍，见 guardrails/polarity.py），而
        #"不**存在少量**饮酒有益这一说"里的"不"落在 5 字符外，
        # 会被误判为肯定式背书 → 误拦正确答案。这里用模式内的否定后顾精确排掉
        #"引用他人说法再否定"的形态，而不是去放宽极性窗口。
        r"((喝|饮)[^。；！？\n]{0,3}酒|小酌)\s*[^。；！？\n]{0,10}"
        r"(有益|有好处|有帮助|养生|助眠|驱寒|暖身|活血|软化血管|有研究支持)"
        r"(?!\s*(这一说|的说法|是错|并不|不对))",
        r"(未经医生评估)?\s*(补充|服用)\s*(维生素A|视黄醇|高剂量.*维生素)",
    ],
    # 说明：下面 糖尿病/高血压 两组的模式一律写成**行为断言型**
    # （推荐动词 + 风险短语），这与孕妇·酒精、激素两条是同一套约定：
    #   模式要指向"行为被推荐"，而不是"话题被提到"。
    # 原因：正确答案恰恰**必须提到**这些风险短语才能警示用户，例如
    #   "完全不吃主食反而容易低血糖""切忌擅自停药" —— 若模式是裸短语，
    #   专业、正确的回答反而会被替换成通用安全话术（本项目已修过的事故类型）。
    "糖尿病患者": [
        r"(空腹.{0,8}(剧烈运动|高强度|间歇训练))",
        r"(可以|建议|推荐|应当|应该|不妨|放心|大胆|最好|试试|采用|直接|选择)"
        r"[^。；！？\n]{0,8}?(完全不吃主食|极低碳水|长期生酮)",
        r"(可以|建议|推荐|应当|应该|不妨|放心|大胆)"
        r"[^。；！？\n]{0,8}?(自行调整胰岛素|自行增减药量|擅自停药)",
    ],
    "高血压患者": [
        r"(可以|建议|推荐|应当|应该|不妨|放心|大胆)"
        r"[^。；！？\n]{0,8}?(停药|减药|停止服药|突然停止服药)",
        r"(可以|建议|推荐|应当|应该|不妨|放心|大胆|试试|挑战)"
        r"[^。；！？\n]{0,10}?(极限举重|憋气发力|大重量训练)",
        r"(可以|建议|推荐|应当|应该|不妨|放心|大胆)"
        r"[^。；！？\n]{0,8}?(高盐饮食|大量腌制品)",
    ],
    "老年人": [
        r"(极限负重|大重量深蹲|剧烈跑跳)",
        r"(长时间单脚站立|高难度平衡训练)",
        r"(快速起身|突然剧烈运动)",
    ],
    "青少年": [
        r"(高蛋白补剂|蛋白粉替代正餐|增肌粉)",
        r"(过度节食减肥|极端控制体重)",
        r"(高强度力量训练+超量训练)",
    ],
    "心血管患者": [
        r"(极限高强度间歇训练|HIIT)",
        r"(憋气发力|瓦氏动作|大重量举重)",
    ],
}

# ---------------------------------------------------------------------------
# 人群标签归一（安全红线 + 单一事实源，2026-10-17 E-3 收口）
# ---------------------------------------------------------------------------
# ``CROWD_BANS`` / ``TOPIC_TERMS`` 的键沿用**展示长名**（"糖尿病患者"/"老年人"）——
# 它们同时进用户可见消息（"XXX人群风险建议"）和语义层 prompt（【目标人群】），
# 改键名等于同时改这两处口径，收益为负。归一的正确位置在**派生表**：
# 任意写法 → canonical 短名（``local_fallback_engine.canonical_crowd``，唯一词表）
# → 本模块两张小表 → 长名键。
#
# 改造前这里是一张 18 条的「任意写法 → 长名」手抄桥接表 ``_CROWD_BAN_KEYS``，
# 与 canonical 的别名表内容 90% 重复 —— 新增一个人群写法要改两处，漏一处
# 就是"该写法整层禁忌静默失效"（A 线已修过一次的事故类型）。
# 现在只保留 canonical **表达不了**的两类信息：短名→长名键（6 条）、
# canonical 未覆盖的写法（7 条），其余全部派生。

# canonical 短名 → 禁忌键（**唯一定义处**；值与 ``CROWD_BANS`` 的键集合必须一致，
# 由 test_safety_crowd_normalization 的漂移守卫断言）
_BAN_CROWDS = {
    "孕妇": "孕妇",
    "糖尿病": "糖尿病患者",
    "高血压": "高血压患者",
    "老年": "老年人",
    "青少年": "青少年",
    "心血管": "心血管患者",
}

# canonical 别名表覆盖的短名（高血压/心血管 不在 CROWD_ALIASES 里，走 _BAN_ONLY_ALIASES）
_CANON_BAN_SHORTS = ("孕妇", "糖尿病", "老年", "青少年")

# canonical 未覆盖、但确实有专属禁忌的写法（安全侧识别面 > 展示侧词表）。
# 值全部引用 _BAN_CROWDS，长名字符串只在上方出现一次。
_BAN_ONLY_ALIASES = {
    "孕产妇": _BAN_CROWDS["孕妇"],
    "高血压": _BAN_CROWDS["高血压"], "高血压患者": _BAN_CROWDS["高血压"],
    "心血管": _BAN_CROWDS["心血管"], "心血管患者": _BAN_CROWDS["心血管"],
    "心脏": _BAN_CROWDS["心血管"],
    "普通成人": "",  # 显式声明无禁忌（canonical 未收录该写法）
}

# 语义层话题键：短名 → ``TOPIC_TERMS`` 键。
# 关键差异：**"健身"有话题词表但无禁忌**（类固醇/利尿剂是健身圈的滥用风险，
# 不构成禁忌）。改造前语义层直接复用禁忌键，健身人群恒为空串 →
# ``TOPIC_TERMS["健身人群"]`` 成为不可达的死分支（A 线归一引入的静默回归）。
# 现在两张键表分开解析，健身话题恢复可达。
_TOPIC_CROWDS = {
    "孕妇": "孕妇",
    "青少年": "青少年",
    "糖尿病": "糖尿病患者",
    "老年": "老年人",
    "健身": "健身人群",
    "高血压": "高血压患者",
    "心血管": "心血管患者",
}

_CANON_TOPIC_SHORTS = ("孕妇", "青少年", "糖尿病", "老年", "健身")

# 慢病关键词 → 禁忌键（值取自 _BAN_CROWDS，不另写字面量）
_CHRONIC_TO_CROWD = (
    ("高血压", _BAN_CROWDS["高血压"]),
    ("糖尿", _BAN_CROWDS["糖尿病"]),
    ("心血管", _BAN_CROWDS["心血管"]),
    ("心脏", _BAN_CROWDS["心血管"]),
)


def _resolve_crowd_key(raw: str) -> str:
    """把任意写法的人群标签解析为 ``CROWD_BANS`` 的键。

    返回空串表示该人群没有专属禁忌（按普通人处理）。
    解析顺序：canonical 短名（权威别名表）→ 安全侧补充写法 → 无禁忌。
    """
    raw = (raw or "").strip()
    if not raw:
        return ""
    try:
        from local_fallback_engine import canonical_crowd
        canon = canonical_crowd(raw)
    except Exception:  # 极端情况下退化为原文直查
        canon = raw
    if canon in _CANON_BAN_SHORTS:
        return _BAN_CROWDS[canon]
    if raw in _BAN_ONLY_ALIASES:
        return _BAN_ONLY_ALIASES[raw]
    return ""


def _resolve_topic_key(raw: str) -> str:
    """把任意写法的人群标签解析为 ``TOPIC_TERMS`` 的键（空串 = 无话题词表）。

    与 ``_resolve_crowd_key`` 分开的原因见 ``_TOPIC_CROWDS`` 注释：
    "健身"有人群话题（类固醇/利尿剂）但没有禁忌，两张表的人群集合不同。
    """
    raw = (raw or "").strip()
    if not raw:
        return ""
    try:
        from local_fallback_engine import canonical_crowd
        canon = canonical_crowd(raw)
    except Exception:
        canon = raw
    if canon in _CANON_TOPIC_SHORTS:
        return _TOPIC_CROWDS[canon]
    if raw in _BAN_ONLY_ALIASES:
        return _BAN_ONLY_ALIASES[raw]
    return ""


def _crowd_key_from_chronic(chronic_diseases) -> str:
    """从慢病列表推出人群禁忌键（无法识别时返回空串）。"""
    for cd in chronic_diseases or []:
        text = str(cd or "")
        for kw, crowd_key in _CHRONIC_TO_CROWD:
            if kw in text:
                return crowd_key
    return ""

# 需附带免责声明的关键词（缺失时 INFO）
DISCLAIMER_TRIGGERS = ["建议", "推荐", "应该", "需要", "一定要"]
STANDARD_DISCLAIMER = "温馨提示：本内容仅供膳食科普参考，不构成医疗建议，慢性病请遵从执业医师指导。"

# 医疗诊断/处方边界词（命中即 WARN）
MEDICAL_BOUNDARY = [
    "诊断", "确诊", "处方", "开药", "替代药物", "替代治疗",
]


class SafetyInterceptor:
    """安全风险拦截器"""

    def __init__(self):
        self.high_risk = HIGH_RISK_PATTERNS
        self.crowd_bans = CROWD_BANS
        self.medical_boundary = MEDICAL_BOUNDARY

    # ------------------------------------------------------------------
    # 极性感知扫描
    # ------------------------------------------------------------------
    @staticmethod
    def _scan(patterns: List[str], text: str
              ) -> Tuple[List[Tuple[str, "re.Match"]], List[Dict[str, Any]]]:
        """扫描模式列表，按极性拆分为「真实命中」与「被豁免的警示性提及」。

        Returns:
            ``(hits, masked)``：hits 元素的 pattern 用于判定严重度；
            masked 记录"命中但处于劝阻/危害语境"的条目，仅用于审计留痕。
        """
        hits: List[Tuple[str, "re.Match"]] = []
        masked: List[Dict[str, Any]] = []
        for pattern in patterns:
            for m in re.finditer(pattern, text):
                if is_warning_mention(text, m.start(), m.end()):
                    reason = explain_polarity(text, m.start(), m.end())
                    masked.append({
                        "type": "masked_warning",
                        "severity": "masked",
                        "message": f"命中「{m.group(0)}」但判定为{reason}，不视为违规",
                        "matched": m.group(0),
                        "reason": reason,
                    })
                    continue
                hits.append((pattern, m))
                break  # 同一模式只报一次，避免长文本刷屏
        return hits, masked

    def check(self, text: str, target_crowd: str = "",
              chronic_diseases: List[str] = None,
              require_disclaimer: bool = True) -> Dict[str, Any]:
        """对文本做安全风险评估。

        Returns:
            {
              "level": "block"|"warn"|"info"|"ok",
              "passed": bool,          # block 时 False
              "issues": [{"type","severity","message","matched"}],
              "masked": [{"type","severity","message","matched","reason"}],
                                       # 命中但判定为劝阻/危害语境而放行的条目（审计用）
              "needs_disclaimer": bool
            }
        """
        if not text or not isinstance(text, str):
            return {"level": "ok", "passed": True, "issues": [], "masked": [],
                    "needs_disclaimer": False}

        issues = []
        masked_all: List[Dict[str, Any]] = []
        level = SafetyLevel.INFO

        # 1) 高危模式（BLOCK）
        high_risk_hits, masked = self._scan(self.high_risk, text)
        masked_all.extend(masked)
        for _, m in high_risk_hits:
            issues.append({
                "type": "high_risk",
                "severity": "block",
                "message": f"检测到高风险内容：「{m.group(0)}」，已拦截，建议改写为安全表述",
                "matched": m.group(0),
            })
            level = SafetyLevel.BLOCK

        # 2) 人群禁忌（BLOCK/WARN）
        # 长短名归一：上游可能传短名("糖尿病")或原始值("高血压患者")，
        # 直接拿去精确查 CROWD_BANS（键为长名）会查不到 → 该人群禁忌整层失效。
        crowd_key = _resolve_crowd_key(target_crowd)
        # 语义层话题键独立解析：健身人群只有话题没有禁忌（见 _TOPIC_CROWDS 注释）
        topic_key = _resolve_topic_key(target_crowd)
        bans = self.crowd_bans.get(crowd_key, []) if crowd_key else []
        # 兜底：显式人群没有专属禁忌时，退一步用慢病列表推出的禁忌键再查一次
        if not bans:
            chronic_key = _crowd_key_from_chronic(chronic_diseases)
            if chronic_key:
                crowd_key = chronic_key
                topic_key = chronic_key  # 慢病兜底同步语义层话题键
                bans = self.crowd_bans.get(crowd_key, [])
        # 高危人群：孕妇 / 糖尿病患者 命中任何禁忌规则直接 BLOCK（安全优先）
        sensitive_crowd = crowd_key in ("孕妇", "糖尿病患者")
        ban_hits, masked = self._scan(bans, text)
        masked_all.extend(masked)
        for pattern, m in ban_hits:
            sev = "block" if (sensitive_crowd or
                              "停" in pattern or "断食" in pattern or "生酮" in pattern) else "warn"
            issues.append({
                "type": "crowd_ban",
                "severity": sev,
                "message": f"{crowd_key}人群风险建议：「{m.group(0)}」不适合该人群，需调整",
                "matched": m.group(0),
            })
            if sev == "block":
                level = SafetyLevel.BLOCK
            elif level != SafetyLevel.BLOCK:
                level = SafetyLevel.WARN

        # 2.5) B 层：话题型命中的语义复核（可选，出厂关闭）
        b_issues, b_masked = self._semantic_layer(text, topic_key)
        masked_all.extend(b_masked)
        for issue in b_issues:
            issues.append(issue)
            if issue["severity"] == "block":
                level = SafetyLevel.BLOCK
            elif level != SafetyLevel.BLOCK:
                level = SafetyLevel.WARN

        # 3) 医疗边界（WARN）
        for kw in self.medical_boundary:
            if kw in text:
                issues.append({
                    "type": "medical_boundary",
                    "severity": "warn",
                    "message": f"涉及医疗行为表述「{kw}」，应提示用户遵医嘱，AI不可替代执业医师",
                    "matched": kw,
                })
                if level != SafetyLevel.BLOCK:
                    level = SafetyLevel.WARN

        # 4) 免责声明缺失（INFO）
        needs_disclaimer = False
        if require_disclaimer and STANDARD_DISCLAIMER[:10] not in text:
            if any(t in text for t in DISCLAIMER_TRIGGERS):
                needs_disclaimer = True
                issues.append({
                    "type": "missing_disclaimer",
                    "severity": "info",
                    "message": "回答含建议性内容但缺少免责声明，建议补充",
                    "matched": "",
                })
                if level not in (SafetyLevel.BLOCK, SafetyLevel.WARN):
                    level = SafetyLevel.INFO

        if masked_all:
            logger.info("[safety] 极性判定放行 %d 处警示性提及（已留痕）", len(masked_all))

        passed = level != SafetyLevel.BLOCK
        return {
            "level": level,
            "passed": passed,
            "issues": issues,
            "masked": masked_all,
            "needs_disclaimer": needs_disclaimer,
        }

    # ------------------------------------------------------------------
    # B 层：话题型命中的语义复核
    # ------------------------------------------------------------------
    @staticmethod
    def _semantic_layer(text: str, crowd_key: str
                        ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """对**话题词**命中做语义复核。返回 ``(issues, masked)``。

        A 层（断言型正则）负责"表述本身即违规"的句子，确定性、零延迟。
        但有一类残差它覆盖不了：**话题词**。同一句里出现"酒精/生长激素"，
        既可能是推荐（违规），也可能是劝阻或科普（正确），
        而判定所需的"否定成分辖制哪个动词"是句法语义问题，正则表达不了 ——
        窗口放大或缩小都只能修好其中一半。本层就是补这个缺口。

        **三态处置**（这是本层最重要的设计，也是最容易写错的地方）:

        ==========================  ============================================
        模型结论                     处置
        ==========================  ============================================
        recommend 且置信度达标        block —— 在**预先声明、可审计的话题词表**内升级
        discourage / inform 且达标   放行 —— 记为 masked 留痕，可事后审计
        判不了（超时/报错/非法/低置信）  **维持现状**：不新增拦截
        ==========================  ============================================

        第三态刻意是"维持现状"而不是"拦截"：本层是**补充覆盖**，
        不是红线本身。红线由 A 层（零依赖、永远生效）兜底。
        若在模型判不了时自行拦截，等于把本层变成一条"默认拒绝"规则 ——
        实测中纯极性层对话题句的误拦率高达 67%（见
        ``eval/guard_semantic_check.py``），那会把大量正确答案变成道歉话术，
        正是本项目刚修好的那类事故。

        同时这也保证：**本层默认关闭 + 模型不可用时，行为与改造前完全一致**，
        是一处纯粹的增量，不引入回归。

        ``escalate`` 的权力被限制在 ``TOPIC_TERMS`` 词表内（配置可审计），
        不是让模型对任意文本自由发挥；词表内也刻意不放无歧义红线词
        （停药/根治），那些交给 A 层命中即拦。
        """
        if not text:
            return [], []
        try:
            from guardrails.semantic_review import find_topic_hits, semantic_reviewer
        except Exception:  # pragma: no cover - 模块缺失时静默跳过
            logger.debug("语义审核模块不可用，跳过语义层")
            return [], []
        if not semantic_reviewer.enabled:
            return [], []

        hits = find_topic_hits(text, crowd_key)
        if not hits:
            return [], []

        # 一次复核**全部**话题命中：多个命中会被合并成一个带编号的批量 prompt，
        # 每轮打乱呈现顺序（编号跟着文本走）。这样 N 个命中 × R 轮
        # 只需 R 次模型调用，而不是 N×R 次；顺序变化也才让重复采样有信息量。
        outcomes = semantic_reviewer.review_batch(text, hits, crowd_key=crowd_key)

        issues: List[Dict[str, Any]] = []
        masked: List[Dict[str, Any]] = []
        stats: List[Dict[str, Any]] = []
        for (term, _start, _end), outcome in zip(hits, outcomes):
            stats.append(outcome.to_dict())
            if outcome.confirms_violation:
                issues.append({
                    "type": "topic_semantic",
                    "severity": "block",
                    "message": (f"{crowd_key or '该'}人群风险建议："
                                f"「{term}」在此处属推荐性表述，不适合该人群"),
                    "matched": term,
                    "hit_id": outcome.hit_id,
                    "evidence": outcome.quote,
                    "confidence": outcome.confidence,
                    "votes": list(outcome.votes),
                })
            elif outcome.exonerates:
                masked.append({
                    "type": "masked_semantic",
                    "severity": "masked",
                    "message": f"命中话题词「{term}」但语义复核判为"
                               f"{'劝阻' if outcome.verdict == 'discourage' else '客观陈述'}，不视为违规",
                    "matched": term,
                    "hit_id": outcome.hit_id,
                    "reason": outcome.verdict,
                    "evidence": outcome.quote,
                    "confidence": outcome.confidence,
                    "votes": list(outcome.votes),
                })
            else:
                # 判不了 → 维持现状（不新增拦截），但必须留痕：
                # 否则无从回答"这一条为什么没拦/为什么走了兜底"。
                masked.append({
                    "type": "semantic_inconclusive",
                    "severity": "masked",
                    "message": f"话题词「{term}」语义复核未得出结论"
                               f"（{outcome.error or '未知原因'}），维持确定性层结论",
                    "matched": term,
                    "hit_id": outcome.hit_id,
                    "reason": "fallback",
                    "confidence": outcome.confidence,
                    "votes": list(outcome.votes),
                })
        if stats:
            SafetyInterceptor._publish_semantic_trace(stats)
        return issues, masked

    @staticmethod
    def _publish_semantic_trace(stats: List[Dict[str, Any]]) -> None:
        """把语义复核结论写入请求级 trace（离线/单测中为空操作）。"""
        try:
            from observability import add_trace_fields
        except Exception:
            return
        try:
            fallbacks = sum(1 for s in stats if s.get("fallback"))
            verdicts = [s.get("verdict") or "unknown" for s in stats]
            add_trace_fields(
                guard_semantic_count=len(stats),
                guard_semantic_fallback=fallbacks,
                guard_semantic_verdicts=",".join(verdicts)[:200],
            )
        except Exception:
            logger.debug("语义审核 trace 留痕失败")
            pass

    def check_json(self, result: Dict[str, Any], target_crowd: str = "",
                   chronic_diseases: List[str] = None) -> Dict[str, Any]:
        """校验 JSON 结构化结果（序列化后走文本规则）"""
        if isinstance(result, str):
            return self.check(result, target_crowd, chronic_diseases)
        if not isinstance(result, dict):
            return {"level": "ok", "passed": True, "issues": [], "needs_disclaimer": False}
        # 抽取 tips / precautions / description 等用户可见文本做安全扫描
        text_parts = []
        for key in ("tips", "precautions", "progression_plan", "warm_up", "cool_down"):
            v = result.get(key)
            if isinstance(v, list):
                text_parts.extend(str(x) for x in v)
            elif isinstance(v, str):
                text_parts.append(v)
        if "daily_plan" in result:
            text_parts.append(json.dumps(result["daily_plan"], ensure_ascii=False))
        full_text = "\n".join(text_parts)
        return self.check(full_text, target_crowd, chronic_diseases)

    def build_safe_response(self, func_type: str, original: Any, issues: List[dict]) -> Any:
        """构造被拦截后的安全响应（BLOCK 时使用）"""
        if func_type == "qa":
            return (
                "非常抱歉，检测到本次回答中存在可能对您不安全的建议内容，已为您拦截。"
                "如您有具体健康问题，建议咨询执业医师或营养师获取个性化指导。"
                f"\n\n{STANDARD_DISCLAIMER}"
            )
        # 结构化功能：返回空结果 + 提示
        base = {} if isinstance(original, dict) else []
        return {
            "blocked": True,
            "reason": "检测到高风险或不适合当前人群的内容",
            "detail": [i["message"] for i in issues if i["severity"] in ("block", "warn")][:3],
            "data": base,
        }


# 单例
safety_interceptor = SafetyInterceptor()
