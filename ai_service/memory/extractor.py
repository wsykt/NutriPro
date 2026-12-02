# -*- coding: utf-8 -*-
"""对话记忆抽取（P2 长期记忆，规则优先）。

原理④：写记忆是"决策"，误写成本高（错误偏好会污染之后所有回答），
所以只做**高置信规则**抽取——确定性、可测试、零模型成本；
模型辅助抽取留待"记忆评测集"建立之后再评估。

抽取类型（5 类，每条 ≤20 字短句）
--------------------------------
- 禁忌（constraint）：不吃X / 对X过敏 / 吃素 / 戒X
- 健康（health）：**第一人称**患病声明（"我查出糖尿病"）——
  折叠自 v1.0 旧系统，但只认声明、不认提问（旧系统把"糖尿病能吃香蕉吗"
  错标成用户患糖尿病，2026-10-15 修复）
- 目标（goal）：正在减脂/控糖/降压…
- 习惯（habit）：习惯/通常/一般 + 短句
- 偏好（preference）：留给模型抽取与手动 API，规则暂不产出

矛盾消解（v1.1 新增）
---------------------
用户会改主意："我现在吃香菜了"必须**退休**旧的"不吃香菜"，
否则记忆越攒越矛盾、注入自相矛盾。撤销只在陈述句生效
（"香菜可以吃了吗"是提问，不撤）。过敏类禁忌不因"改口味"撤销
（过敏是医学事实，不是偏好）。

找不到就返回空 —— 宁缺毋滥。
"""

import logging
import re
from typing import Any, Dict, List, Tuple

from . import store as _store

logger = logging.getLogger(__name__)

# 一条消息最多沉淀 3 条记忆（防长文本一次灌爆）
_MAX_PER_MESSAGE = 3

# 明显不是记忆的噪声捕获（正则的保守兜底）
_STOPWORDS = {"这套", "那套", "这一套", "那一套", "亏", "哑巴亏"}
# 句尾语气词（捕获片段若落在这里说明没吃到东西）
_PARTICLES = {"了", "啦", "的", "吧", "吗", "呢", "呗", "哟", "啊", "呀"}

# 过敏：对(花生/海鲜)过敏
_ALLERGY = re.compile(r"对([\u4e00-\u9fa5A-Za-z0-9]{1,8}?)过敏")

# ---- 过敏声明的上下文闸门（2026-10-31 补） ----
#
# `对X过敏` 这个模式本身分不清三种情况，而三者的后果完全不同：
#
#   1. 「我**不**对花生过敏」   → 抽成"对花生过敏"，把能吃的东西记成禁忌
#   2. 「我**孩子**对花生过敏」 → 记成用户本人过敏（subject 错了）
#   3. 「我**对花生过敏吗**」   → 用户在提问，不是声明
#
# 错记禁忌的代价不对称：漏记一条最多少一次提醒；错记一条会长期误伤
# （每次推荐都避开用户本来能吃的东西，而且用户不知道是为什么）。
# 所以这里**宁可漏记，不可错记**。
_NEG_BEFORE = re.compile(r'(不|没|没有|无|未|别|非|从不|并不)\s*$')
_THIRD_PARTY = re.compile(
    r'(孩子|儿子|女儿|宝宝|娃|妈妈|爸爸|妈|爸|母亲|父亲|老公|老婆|爱人|家人|父母|'
    r'爷爷|奶奶|姥姥|姥爷|外公|外婆|哥|姐|弟|妹|叔|姨|舅|姑|'
    r'岳父|岳母|公公|婆婆|他|她|朋友|同事|室友|同学)\s*'
    # 主体与动词之间常见的副词/引述词（"我妈**也**不吃"、"我朋友**说**对花生过敏"）
    r'(?:也|都|还|就|又|再|从|以前|之前|过去|现在|平时|平常|经常|每天|常常|'
    r'总是|总|从不|从来|向来|一向|始终|最近|一直|已经|说过|说|讲过|表示|觉得|认为)*\s*$')
_QUESTION_AFTER = re.compile(r'^\s*(?:了|的)?\s*(吗|么|呢|吧|\?|？)')
# 假设句不是本人事实（"如果我对花生过敏""假设我不吃香菜"）
_HYPOTHETICAL = re.compile(
    r'(?:我)?(?:如果|假如|假设|要是|万一|倘若|若是|若)(?:我)?\s*$')
# 主观猜测不能当确诊（"我觉得我有糖尿病""我怀疑我患有高血压"）
_HEALTH_SPECULATION = re.compile(
    r'(?:我)?(?:觉得|感觉|好像|似乎|怀疑|担心|害怕|可能|也许|大概|'
    r'说不定|听说|据说|不确定)\s*$')


def _subject_reject(text: str, start: int, window: int = 8) -> str:
    """第三人称主体闸门：家人/朋友的忌口、目标、习惯不能记成用户本人。

    2026-11-14 补：此前闸门只护住过敏声明，导致"我爸不吃香菜""我女儿在减脂"
    "我老婆习惯早起"被记成用户本人的约束/目标/习惯。subject 错了比不记更糟，
    因此所有规则抽取统一过这道闸门（宁可漏记，不可错记）。
    """
    before = text[max(0, start - window):start]
    if _HYPOTHETICAL.search(before):
        return 'hypothetical'
    return 'third_party' if _THIRD_PARTY.search(before) else ''


def _context_reject(text: str, start: int, end: int, window: int = 8) -> str:
    """过敏声明的上下文检查。返回拒绝原因，'' 表示放行。"""
    before = text[max(0, start - window):start]
    if _NEG_BEFORE.search(before):
        return 'negated'
    if _HYPOTHETICAL.search(before):
        return 'hypothetical'
    if _THIRD_PARTY.search(before):
        return 'third_party'
    if _QUESTION_AFTER.search(text[end:end + 4] or ''):
        return 'question'
    return ''

# 忌口：不吃X / 不喜欢X / 讨厌X / 忌口X
# 捕获组：(动词)(对象)；对象用非贪婪 + 前瞻收尾（标点/语气词/连接词/句末），
# 避免把"不吃香菜可以吗"的"香菜可以吗"整段吞进去。
_AVOID = re.compile(
    r"(?:我)?(不吃|不喜欢吃|不喜欢|讨厌|受不了|忌口)(?:吃)?"
    r"([\u4e00-\u9fa5A-Za-z0-9]{1,8}?)"
    r"(?=[，,。.！!？?；;、\s]|$|吗|呢|啊|吧|呀|了|啦|哦|和|跟|还有|可以|行不|好不)")

# 戒断：戒辣 / 戒糖 / 戒掉咖啡 → 禁忌"不吃X"
# 前瞻收尾：别把"戒辣了"的"了"吞进捕获（与 _AVOID 同款设计）
_QUIT = re.compile(r"(?:我)?(?:最近|已经|开始)?(?:戒掉|戒了|戒|断了)"
                   r"([\u4e00-\u9fa5A-Za-z0-9]{1,6}?)"
                   r"(?=[，,。.！!？?；;、\s]|$|吗|呢|啊|吧|呀|了|啦)")

# 素食：吃素 / 素食者 / 纯素 / 全素
_VEG = re.compile(r"(?:我)?(?:吃素|是素食者|素食主义者|纯素食?|全素)")

# 目标：正在(减脂/控糖…)
# 引导词扩充（2026-10-16 实测）：口语里"在/正在"之外，"我要控糖""我打算减脂"
# "我准备断碳"同样是在声明目标，但原正则一个都抓不到 → 目标记忆静默漏记。
# 捕获组是**固定词表**（减脂|控糖…），所以放宽引导词不会把"我要吃苹果"误记成目标。
_GOAL = re.compile(
    r"(?:我)?(?:在|正在|打算|准备|计划|要|想|同时|还有|另外)"
    r"(减脂|减重|减肥|增肌|控糖|降糖|降压|备孕)")

# 习惯：习惯/通常/一般 + 短句
# 引导词扩充同上（实测"我经常游泳""我平时都靠跑步"全被漏掉）。
# "都"等副词不计入记忆内容（否则习惯会记成"都靠跑步"）。
_HABIT = re.compile(
    r"(?:我)?(?:习惯|通常|一般|经常|平时|每天|常常|基本)(?:都)?(?:在|会|是|靠|吃)?"
    r"([\u4e00-\u9fa5A-Za-z0-9]{2,16}?)(?=[，,。.！!？?；;、\s]|$)")

# 正向偏好：喜欢吃辣 / 爱喝豆浆 / 偏爱清淡
# 只认**明确的第一人称陈述**：否定的"不喜欢"走上面的忌口规则（constraint），
# 问句、第三人称、假设句一律不记（与其它规则同一道闸门）。
_PREFER = re.compile(
    r"(?:我)?(?:特别|最|很|非常|比较|挺|更)?(?:喜欢|爱吃|爱喝|偏爱|偏好)"
    r"(?:吃|喝)?(?:的)?"
    r"([\u4e00-\u9fa5A-Za-z0-9]{1,8}?)"
    r"(?=[，,。.！!？?；;、\s]|$|吗|呢|啊|吧|呀|了|啦|哦|和|跟|还有)")

# 健康声明：第一人称 + 患病动词（折叠自 v1.0 旧系统，修掉"问病错标得病"）
_CHRONIC_DECL = re.compile(r"我(?:有|患有|查出了?|确诊了?|被诊断为?|得了)")
_CHRONIC_DISEASES = (
    "糖尿病", "高血压", "高血脂", "高血糖", "脂肪肝", "痛风",
    "甲状腺", "甲减", "甲亢", "冠心病", "胃炎", "胃溃疡", "肾病", "贫血",
)

# 撤销信号（用户改主意）：返回 (对象列表, 是否撤销全部禁忌)
# ⚠️ 只认陈述句：问句形态（"香菜可以吃了吗"）天然不匹配——
# 疑问词"吗"挡在动词与"了"之间；仍加尾部问句兜底（"…了吧？"）。
_REVOKE_PATTERNS = [
    # "我最近不吃素了" = 恢复吃荤，是**撤销**忌口，不是新增忌口。
    # 放在最前：这条必须先于下面"能吃X了"的形态被识别。
    re.compile(r"(?:我)?(?:最近|已经|现在|如今)?(?:不再|不)(?:吃|喝|忌口)"
               r"([\u4e00-\u9fa5A-Za-z0-9]{1,6}?)了"),
    re.compile(r"(?:现在|开始|如今)(?:也)?(?:能|可以)?(?:吃|喝)"
               r"([\u4e00-\u9fa5A-Za-z0-9]{1,6}?)了"),
    re.compile(r"([\u4e00-\u9fa5A-Za-z0-9]{1,6}?)(?:现在)?(?:可以|能)(?:吃|喝)了"),
]
_REVOKE_ALL = re.compile(r"(?:不忌口|不挑食|什么都吃)了")
_QUESTION_TAIL = re.compile(r"[吗呢？?]|怎么|如何|是否|能不能|可不可以")


def _verb_norm(verb: str) -> str:
    """把忌口动词归一：不吃/忌口→不吃；其余→不喜欢。"""
    return "不吃" if verb in ("不吃", "忌口") else "不喜欢"


def _is_question_tail(text: str, end: int) -> bool:
    """撤销匹配点之后若紧跟问句特征 → 视为提问，不撤销。"""
    return bool(_QUESTION_TAIL.search(text[end:end + 8]))


def extract(text: str) -> List[Dict[str, Any]]:
    """从一段用户消息中抽取候选记忆（不落库）。

    返回 [{kind, content, confidence}, ...]，最多 3 条，去重。
    """
    text = (text or "").strip()
    if len(text) < 2:
        return []
    found: List[Dict[str, Any]] = []
    seen = set()

    def _push(kind: str, content: str, confidence: float) -> None:
        content = (content or "").strip()
        if not content:
            return
        key = (kind, content)
        if key in seen or len(found) >= _MAX_PER_MESSAGE:
            return
        seen.add(key)
        found.append({"kind": kind, "content": content,
                      "confidence": confidence})

    for m in _ALLERGY.finditer(text):
        why = _context_reject(text, m.start(), m.end())
        if why:
            # 有意丢弃，不是遗漏 —— 见 `_context_reject` 上方的说明。
            logger.debug("跳过过敏声明（%s）：%s", why, m.group(0))
            continue
        _push(_store.KIND_CONSTRAINT, f"对{m.group(1)}过敏", 0.95)

    for m in _AVOID.finditer(text):
        token = m.group(2)
        if token in _STOPWORDS or token in _PARTICLES:
            continue
        if _subject_reject(text, m.start()):
            continue
        # "不吃X了" 是**撤销**（恢复吃），不是新增忌口。
        # 之前这里会把它记成"不吃X"，于是用户说"我最近不吃素了"，
        # 记忆里反而多出一条"不吃素" —— 语义完全反了。
        if text[m.end():m.end() + 1] == "了":
            continue
        _push(_store.KIND_CONSTRAINT,
              f"{_verb_norm(m.group(1))}{token}", 0.9)

    for m in _QUIT.finditer(text):
        token = m.group(1)
        if token in _STOPWORDS or token in _PARTICLES:
            continue
        if _subject_reject(text, m.start()):
            continue
        _push(_store.KIND_CONSTRAINT, f"不吃{token}", 0.85)

    _veg_m = _VEG.search(text)
    if _veg_m:
        # "不吃素了"里也含"吃素"，但那是**放弃素食**，不是成为素食者
        _before = text[max(0, _veg_m.start() - 2):_veg_m.start()]
        _after = text[_veg_m.end():_veg_m.end() + 1]
        if not ("不" in _before or _after == "了") and not _subject_reject(
                text, _veg_m.start()):
            _push(_store.KIND_CONSTRAINT, "素食者", 0.9)

    # 健康声明：第一人称动词之后 20 字内出现病名才记
    # （"我查出糖尿病"✓；"糖尿病能吃香蕉吗"✗——旧系统在此错标）
    for decl in _CHRONIC_DECL.finditer(text):
        if _subject_reject(text, decl.start()):
            continue
        before = text[max(0, decl.start() - 8):decl.start()]
        if _HEALTH_SPECULATION.search(before):
            continue  # "我觉得/怀疑/听说我有糖尿病" 是猜测，不是确诊
        clause = text[decl.start():decl.start() + 20]
        for disease in _CHRONIC_DISEASES:
            if disease in clause:
                end = decl.start() + clause.find(disease) + len(disease)
                if _QUESTION_AFTER.search(text[end:end + 4] or ''):
                    continue  # "我有糖尿病吗" 是问病，不是得病
                _push(_store.KIND_HEALTH, f"患有{disease}", 0.9)

    for m in _GOAL.finditer(text):
        if _subject_reject(text, m.start()):
            continue
        _push(_store.KIND_GOAL, f"正在{m.group(1)}", 0.8)

    for m in _PREFER.finditer(text):
        token = m.group(1)
        if token in _STOPWORDS or token in _PARTICLES or token in ("吃", "喝", "的"):
            continue
        # "我喜欢这个建议/那个方案"是评价，不是饮食偏好；宁漏勿错。
        if token.startswith(("这个", "那个", "这样", "这种", "这些", "那些")) \
                or token in ("它", "你", "他", "她", "建议", "方案", "回答", "答案"):
            continue
        if _subject_reject(text, m.start()):
            continue
        # 否定句不是正向偏好（"我不喜欢吃香菜"由忌口规则记成 constraint）。
        before = text[max(0, m.start() - 6):m.start()]
        if _NEG_BEFORE.search(before) or re.search(
                r"不(?:太|怎么|是|会|想)?\s*$", before):
            continue
        if _QUESTION_AFTER.search(text[m.end():m.end() + 4] or ''):
            continue
        _push(_store.KIND_PREFERENCE, f"喜欢{token}", 0.85)

    for m in _HABIT.finditer(text):
        if _subject_reject(text, m.start()):
            continue
        _push(_store.KIND_HABIT, m.group(1), 0.6)

    return found


def detect_revocations(text: str) -> Tuple[List[str], bool]:
    """检测"用户改主意"信号。

    返回 (对象列表, 是否撤销全部禁忌)。
    只认陈述句；过敏类禁忌的豁免由调用方处理（过敏是医学事实）。
    """
    text = (text or "").strip()
    tokens: List[str] = []
    for pat in _REVOKE_PATTERNS:
        for m in pat.finditer(text):
            if _is_question_tail(text, m.end()):
                continue
            # "我爸现在吃香菜了"是家人的变化，不能撤销用户本人的忌口
            if _subject_reject(text, m.start()):
                continue
            tok = m.group(1)
            if tok and tok not in tokens and tok not in _PARTICLES:
                tokens.append(tok)
    all_m = _REVOKE_ALL.search(text)
    retire_all = bool(all_m) and not _subject_reject(text, all_m.start())
    return tokens, retire_all


def apply_revocations(user_id: Any, text: str) -> int:
    """按撤销信号退休旧的禁忌记忆。返回退休条数。

    - "不吃香菜" + "我现在吃香菜了" → 退休"不吃香菜"；
    - 过敏类（"对X过敏"）不因改口味撤销；
    - 退休写 trace（memory_retired），失败静默。
    """
    tokens, retire_all = detect_revocations(text)
    if not tokens and not retire_all:
        return 0
    uid = str(user_id).strip() if user_id is not None else ""
    if not uid or uid == "0":
        return 0
    retired = 0
    try:
        active = _store.memory_store.active_for(uid, limit=50)
        for it in active:
            if it["kind"] != _store.KIND_CONSTRAINT:
                continue
            content = it["content"]
            if "过敏" in content:
                continue  # 过敏是医学事实，不随口味撤销
            hit = retire_all or any(tok in content for tok in tokens)
            if hit and _store.memory_store.retire(it["id"]):
                retired += 1
        if retired:
            logger.info("长期记忆退休 %d 条（user=%s，撤销信号）", retired, uid)
            try:
                from observability import add_trace_fields
                add_trace_fields(memory_retired=retired)
            except Exception:
                pass
    except Exception as e:
        logger.debug("记忆撤销跳过：%s", e)
    return retired


def extract_and_store(text: str, *, user_id: Any, source: str = "chat") -> int:
    """抽取并写入长期记忆，同时处理撤销。返回**新增**条数（重复不计）。

    任何异常返回 0 —— 记忆是增益，不是依赖，绝不打断对话。
    """
    try:
        added = 0
        for item in extract(text):
            rec = _store.memory_store.add(
                user_id=user_id, content=item["content"],
                kind=item["kind"], source=source,
                confidence=item["confidence"],
                # 写入依据：只截用户原话，保证"来源可查"且不膨胀隐私面
                source_text=text.strip()[:120])
            if rec:
                added += 1
                # V2.1：新记忆即时归块（冷层按块检索，块必须在写入时就存在）
                _store.memory_store.assign_block(rec)
        # 撤销必须在新增之后跑：同一条消息可能既声明新偏好又撤销旧的
        apply_revocations(user_id, text)
        if added:
            logger.info("长期记忆 +%d（user=%s）", added, user_id)
        return added
    except Exception as e:
        logger.debug("记忆抽取跳过：%s", e)
        return 0
