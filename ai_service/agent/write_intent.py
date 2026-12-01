# -*- coding: utf-8 -*-
"""写回意图识别（F-6 两段式写回流的第一段：AI 提议）。

设计纪律（写操作的数据必须是用户明说的）
--------------------------------------
1. **宁可漏，不可编**：抽不到时长/份量就不构成提议 —— 绝不用"默认 30 分钟"
   "默认 100 克"之类的东西替用户补数据。写错一条记录比不记一条更难发现。
2. **疑问句不触发**："怎么记录运动？"是提问不是写意图。
3. **只认保守模式**：记录动词 + 名词 + 数量三要素齐全才提议。
   运动 = 运动名词 + 时长；饮食 = 食物 + 可换算份量 + 餐次/时间。
4. **提议 ≠ 执行**：本模块只产出提议载荷；真正落库必须经用户确认
   （connectors 的 write 闸门 + confirm=True），两段之间隔着一次点击。
5. **食物解析不唯一时不猜**（WP-05）：说"吃了鸡蛋"而库里有多个鸡蛋条目时，
   该条带 ``candidates``，由用户选具体食物后才允许落库。
6. **一条消息多个食物 = 一个含多条明细的提议**（docs/194）：每条独立解析份量
   与食物；**任何一条解析不到或有歧义，整批不提交**——歧义条目带候选等待选择，
   解析不到的条目写进 ``blocked`` 并在反馈里点名，绝不只写其中几条。
7. **候选按相似度排序**（docs/194）：完全同名 > 去括号同名 > 前缀 > 包含 > 别名，
   排序只影响展示顺序，不改变"同名多条仍走候选、不自动选一条"的规则。

返回的提议载荷形态::

    {
        "connector": "exercise_add",       # 对应 connectors 里的 write 连接器
        "params": {"exercise_type": "跑步", "duration_min": 30,
                   "record_date": "2026-10-17", "client_token": "…"},
        "summary": "跑步 30 分钟（今天）",   # 提议卡上显示的一句话
        "impact": "将新增 1 条运动记录……",  # 影响范围（确认前必须可见）
    }

饮食提议在 ``params`` 里只放共享字段（日期/餐次/幂等令牌），逐条明细放在
``items``；某条有歧义时该条带 ``candidates``，解析不到时顶层带 ``blocked``
（此时卡上任何一条都不能提交）。
"""

import re
import uuid
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple

from constants.food_units import (
    ITEM_GRAM_PER_UNIT, UNIT_TO_GRAMS, portion_basis, single_item_grams,
)

# 记录动词：明确表达"记下来"的意图（含口语填充变体：登个记/记一记/记录下）
_RECORD_VERB_RE = re.compile(
    r"(记一下|记一记|记录一下|记录下|帮我记|帮忙记|记下|记录|登记一下|登记|"
    r"登录一下|登录|登个记|录入|存档|留个记录)")
# 运动名词（与 planner._EXERCISE_RE 同源口径，避免两套词表）
_EXERCISE_NOUN_RE = re.compile(
    r"(跑步|慢跑|快走|步行|游泳|瑜伽|健身|力量训练|举铁|撸铁|骑行|自行车|"
    r"跳绳|跳舞|篮球|足球|羽毛球|乒乓球|爬山|徒步|拉伸|普拉提|有氧|无氧|训练|运动|锻炼)")
# 时长：N分钟/N个小时/N小时/N个钟头（中文数字只认 1-2 位阿拉伯与常见口语）
_DURATION_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(分钟|分|个?小时|个?钟头|个小时|mins?|minutes?)")
# 问句/求助形态：这些不是写意图
_QUESTION_RE = re.compile(r"(怎么|如何|怎样|哪些|什么|多少|吗|呢|？|\?)")
# 日期词
_DATE_TODAY_RE = re.compile(r"(今天|今日|这会儿|刚刚)")
_DATE_YESTERDAY_RE = re.compile(r"(昨天|昨日)")
_DATE_BEFORE_YESTERDAY_RE = re.compile(r"(前天)")
_DATE_MD_RE = re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]")
_DATE_D_RE = re.compile(r"(\d{1,2})\s*[日号](?!\s*[\d月])")

# 时长单位 → 分钟的换算（口语量词都覆盖）
_UNIT_TO_MIN = {
    "分钟": 1, "分": 1, "min": 1, "mins": 1, "minutes": 1, "minute": 1,
    "小时": 60, "个小时": 60, "小时": 60, "个钟头": 60, "钟头": 60,
    "hour": 60, "hours": 60, "hr": 60, "h": 60,
}


def _parse_duration_min(text: str) -> Optional[int]:
    """抽取时长（分钟）。取第一个命中；0 或超 24h 视为无效。"""
    m = _DURATION_RE.search(text)
    if not m:
        return None
    value = float(m.group(1))
    unit = m.group(2)
    factor = _UNIT_TO_MIN.get(unit)
    if factor is None:  # 兜底：按单位包含关系判断
        factor = 60 if "时" in unit or "钟" in unit or "h" in unit.lower() else 1
    minutes = int(round(value * factor))
    if minutes <= 0 or minutes > 1440:
        return None
    return minutes


def _parse_record_date(text: str, today: Optional[date] = None) -> Optional[str]:
    """抽取记录日期（ISO）。默认今天；明天及以后不认（不能替用户预记未来）。"""
    today = today or date.today()
    if _DATE_BEFORE_YESTERDAY_RE.search(text):
        d = today - timedelta(days=2)
        return d.isoformat()
    if _DATE_YESTERDAY_RE.search(text):
        return (today - timedelta(days=1)).isoformat()
    if _DATE_TODAY_RE.search(text):
        return today.isoformat()
    md = _DATE_MD_RE.search(text)
    if md:
        month, day = int(md.group(1)), int(md.group(2))
        year = today.year
        try:
            d = date(year, month, day)
        except ValueError:
            return None
        # 日期在未来（含同年份已过的月日被误判）→ 视为无效，不让用户预记
        if d > today:
            return None
        return d.isoformat()
    dm = _DATE_D_RE.search(text)
    if dm:
        day = int(dm.group(1))
        if 1 <= day <= 31:
            try:
                d = date(today.year, today.month, day)
            except ValueError:
                return None
            if d > today:
                return None
            return d.isoformat()
    return today.isoformat()


def _clean_exercise_type(text: str) -> str:
    """从原话里取出运动类型词（取第一个命中的名词）。"""
    m = _EXERCISE_NOUN_RE.search(text)
    return m.group(0) if m else "运动"


def detect_write_intent(message: str,
                        today: Optional[date] = None) -> Optional[Dict[str, Any]]:
    """识别写回意图，返回提议载荷；不构成提议返回 None。

    ``today`` 可注入（测试用），生产不传。
    运动优先于饮食：两句同时命中时只提议运动（不改变既有运动写回行为）。
    """
    text = (message or "").strip()
    if not text:
        return None
    # 问句形态一律不触发（"怎么记录？"是提问）
    if _QUESTION_RE.search(text):
        return None
    if not _RECORD_VERB_RE.search(text):
        return None

    exercise = _detect_exercise_intent(text, today=today)
    if exercise:
        return exercise
    return _detect_diet_intent(text, today=today)


def _new_client_token() -> str:
    """一次提议一个幂等令牌：确认/重试携带同一个值，写端据此去重。"""
    return uuid.uuid4().hex


def _detect_exercise_intent(text: str,
                            today: Optional[date] = None) -> Optional[Dict[str, Any]]:
    if not _EXERCISE_NOUN_RE.search(text):
        return None
    minutes = _parse_duration_min(text)
    if minutes is None:
        return None  # 抽不到时长 → 不构成提议（绝不编数据）

    record_date = _parse_record_date(text, today=today)
    if not record_date:
        return None

    exercise_type = _clean_exercise_type(text)
    when_label = _when_label(record_date, today=today)
    return {
        "connector": "exercise_add",
        "params": {
            "exercise_type": exercise_type,
            "duration_min": minutes,
            "record_date": record_date,
            "client_token": _new_client_token(),
        },
        "summary": f"{exercise_type} {minutes} 分钟（{when_label}）",
        "impact": (f"将新增 1 条运动记录（{when_label}）："
                   f"{exercise_type} {minutes} 分钟，可在「运动记录」中修改或删除"),
    }


# ==============================================================
# 饮食写回（WP-05）
# ==============================================================

# 餐次词（含口语说法）；先认显式餐次，再认时间词
_DIET_MEAL_RE = re.compile(r"(早餐|早饭|午餐|中餐|午饭|晚餐|晚饭|加餐|夜宵|宵夜|零食|下午茶)")
_DIET_TIME_RE = re.compile(r"(早上|早晨|上午|中午|下午|晚上|夜里|睡前)")
_MEAL_CANON = {
    "早餐": "早餐", "早饭": "早餐", "早上": "早餐", "早晨": "早餐", "上午": "早餐",
    "午餐": "午餐", "中餐": "午餐", "午饭": "午餐", "中午": "午餐",
    "晚餐": "晚餐", "晚饭": "晚餐", "晚上": "晚餐", "夜里": "加餐", "睡前": "加餐",
    "加餐": "加餐", "夜宵": "加餐", "宵夜": "加餐", "零食": "加餐",
    "下午茶": "加餐", "下午": "加餐",
}

# 份量：阿拉伯/中文数字 + 克重或生活量词（与 constants.food_units 对齐）
_DIET_AMOUNT_RE = re.compile(
    r"(?P<num>\d+(?:\.\d+)?|[一二两三四五六七八九十半]+)\s*"
    r"(?P<unit>kg|千克|ml|毫升|g|克|碗|杯|个|根|条|块|片|份|勺|两|斤|盒|袋|包|颗|粒|只|瓶|罐)")

# 食物名识别（docs/207）：不再维护"收尾字白名单"。
# 旧实现要求食物名收尾落在白名单里，导致"馒头/包子/香蕉/橙子/梨"这类
# 收尾不在表内的日常食物被判成"没有识别到食物名"，连"找不到"都说不出口。
# 现在的口径：
#   1) 份量旁边的片段先按食物库匹配判断（exact/括号同名/前缀/包含/别名）；
#   2) 库里确实没有的，只要片段长度合理且不含动词/时间等噪声字，就当作
#      食物名文本带着——用于点名"第 N 条「X」在食物库中找不到"；
#   3) 真正是否写库仍只由食物库解析 + 用户确认决定，这里放宽不会造成
#      静默替换或猜测。
# 食物名切割：连词/标点后属于下一项
_FOOD_STOP_RE = re.compile(r"[和跟与及、，,。．；;：:！!？?\s]|还有|以及|外加|然后")

# 份量片段首尾的噪声词（记录动词/吃喝动词/语气词）。
# 只在"整段识别不出食物"时才尝试剥离，剥离后必须仍能识别为食物才算数；
# 餐次词不放进首部噪声，避免把"午餐肉""下午茶"这类食物名剥坏。
_FOOD_LEAD_NOISE = (
    "帮我记一下", "帮我记录一下", "帮我记", "帮我记录", "记录一下", "记一下",
    "登记一下", "登录一下", "记一记", "记下", "记录", "登记", "登录", "录入",
    "存档", "吃完了", "喝完了", "吃了", "喝了", "吃", "喝", "了", "的",
    "还有", "以及", "外加", "然后", "又", "再", "还",
)
# 片段尾部噪声：食物名后面直接跟餐次/日期/语气词（无标点）时剥离。
_FOOD_TAIL_NOISE = (
    "早餐", "早饭", "午餐", "中餐", "午饭", "晚餐", "晚饭", "加餐", "夜宵",
    "宵夜", "零食", "下午茶", "今天", "今日", "昨天", "昨日", "前天",
    "早上", "早晨", "上午", "中午", "下午", "晚上", "左右", "大概", "差不多",
    "了", "的", "吧", "呢", "啊", "哦", "嘛", "呀", "哈",
)
# 片段中间出现这些词 → 食物名到此为止（"馒头早餐" → "馒头"）。
# 只认 index > 0 的命中，"午餐肉""下午茶"这种词头命中不算。
_FOOD_INNER_STOP_WORDS = (
    "早餐", "早饭", "午餐", "中餐", "午饭", "晚餐", "晚饭", "加餐", "夜宵",
    "宵夜", "零食", "下午茶", "今天", "今日", "昨天", "昨日", "前天",
    "早上", "早晨", "上午", "中午", "下午", "晚上",
)
_FOOD_BAD_RE = re.compile(r"(吃|喝|记|录|了|今|明|昨|早|午|晚|餐|点|分|小时|分钟)")

_CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
           "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_number(s: str) -> Optional[float]:
    """中文数字 → 数值（支持 半/一~九/十/十二/二十/二十五）。"""
    if not s:
        return None
    if s == "半":
        return 0.5
    if all(ch in _CN_NUM for ch in s):
        value = 0
        for ch in s:
            value = value * 10 + _CN_NUM[ch]
        return float(value)
    if "十" in s:
        left, _, right = s.partition("十")
        tens = _CN_NUM.get(left, 1) if left else 1
        ones = _CN_NUM.get(right, 0) if right else 0
        if left and left not in _CN_NUM:
            return None
        if right and right not in _CN_NUM:
            return None
        return float(tens * 10 + ones)
    return None


def _parse_amount_number(raw: str) -> Optional[float]:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return _cn_number(raw)


def _diet_portion(num: float, unit: str, food: str) -> Dict[str, Any]:
    """份量 → 克，或明确标记"需用户确认"。

    返回 ``{"grams", "basis", "options", "needs_confirm"}``：
    - 面包按"一包 50g"给出 1片=50g / 1片=25g 两个口径（options 里带总克重）；
    - 牛奶按杯给出 150/250/350ml 三个常见杯型；
    - 个/只/颗/粒/枚 只有食物库里有单一口径时才折算（鸡蛋 50g/个）；
    - 找不到依据时 grams=None + needs_confirm=True，绝不退化成通用 15g/50g。
    """
    result: Dict[str, Any] = {"grams": None, "basis": "",
                              "options": [], "needs_confirm": False}
    if num is None or num <= 0:
        return result
    if unit in ("kg", "千克"):
        grams = num * 1000
    elif unit == "斤":
        grams = num * 500
    elif unit == "两":
        grams = num * 50
    elif unit in ("g", "克", "ml", "毫升"):
        grams = num
    elif unit in ("个", "只", "颗", "粒", "枚"):
        per = single_item_grams(food, unit)
        if per is None:
            result["needs_confirm"] = True
            result["basis"] = f"「{food}」按{unit}没有可靠规格，请填写克重"
            return result
        grams = num * per
    elif unit in ("片", "杯"):
        basis = portion_basis(food, unit)
        if basis is None:
            result["needs_confirm"] = True
            result["basis"] = f"「{food}」按{unit}无法可靠折算，请填写克重"
            return result
        options = []
        for opt in basis.get("options") or ():
            per = float(opt["grams"])
            total = int(round(num * per))
            options.append({
                "grams": total,
                "per_piece_grams": int(per),
                "label": f"{opt['label']}（{_fmt_qty(num)}{unit}共 {total}g）",
            })
        pack_label = str(basis.get("pack_label") or "")
        if len(options) > 1:
            result["options"] = options
            result["needs_confirm"] = True
            opts_text = " 或 ".join(
                f"1{unit} = {opt['per_piece_grams']}g" for opt in options)
            result["basis"] = ((pack_label + "；") if pack_label else "") + \
                f"可选 {opts_text}，未选择前不保存"
            return result
        grams = options[0]["grams"] if options else None
        if grams is None:
            result["needs_confirm"] = True
            result["basis"] = f"「{food}」按{unit}无法可靠折算，请填写克重"
            return result
        result["basis"] = ((pack_label + "；") if pack_label else "") + \
            options[0]["label"]
    else:
        per_unit = UNIT_TO_GRAMS.get(unit)
        if not per_unit:
            return result
        grams = num * per_unit
    grams = int(round(grams))
    if grams <= 0 or grams > 5000:
        return result
    result["grams"] = grams
    return result


def _food_tail_variants(seg: str) -> List[str]:
    """去掉尾部噪声词后的变体（长的在前）。"""
    out: List[str] = []
    cur = seg
    while cur:
        hit = next((w for w in _FOOD_TAIL_NOISE
                    if cur.endswith(w) and len(cur) > len(w)), None)
        if not hit:
            break
        cur = cur[:-len(hit)]
        if cur not in out:
            out.append(cur)
    return out


def _strip_food_lead(seg: str) -> str:
    """去掉片段开头粘上的记录动词/吃喝动词/语气词（可连续去多层）。"""
    cur = seg
    for _ in range(4):
        hit = next((w for w in _FOOD_LEAD_NOISE if cur.startswith(w)
                    and len(cur) > len(w)), None)
        if not hit:
            break
        cur = cur[len(hit):]
    return cur


def _cut_at_inner_stop(seg: str) -> str:
    """食物名后面直接跟餐次/日期词时，从该词处截断（"馒头早餐"→"馒头"）。"""
    cut = len(seg)
    for w in _FOOD_INNER_STOP_WORDS:
        idx = seg.find(w)
        if idx > 0:
            cut = min(cut, idx)
    return seg[:cut]


def _best_match_kind(query: str,
                     catalog: List[Dict[str, Any]]) -> Optional[str]:
    """片段与食物库的最高匹配层级（只用于判断"这段像不像食物名"）。"""
    best, best_weight = None, 0
    for row in catalog or []:
        kind = _match_kind(query, str(row.get("food_name") or ""))
        if not kind:
            continue
        weight = _MATCH_WEIGHTS.get(kind, 0)
        if weight > best_weight:
            best, best_weight = kind, weight
    return best


def _looks_like_food(seg: str, catalog: List[Dict[str, Any]]) -> bool:
    """片段能不能当食物名：食物库匹配优先，收尾字符只兜底（docs/207）。"""
    if not seg:
        return False
    kind = _best_match_kind(seg, catalog)
    if len(seg) == 1:
        # 单字只在库内精确同名时接受："梨"可以；"水"不能因为"水萝卜"前缀命中
        # 就把"两杯水"记成水萝卜这类近似食物。
        return kind in ("exact", "bracket_exact")
    if kind in ("exact", "bracket_exact", "prefix", "contains", "alias"):
        return True
    # 反向包含（库名只是片段一部分）或库内无匹配：再要求片段本身"像食物名"，
    # 避免把"牛肉面很好吃"这类整句当成食物名。
    return _is_food_name(seg)


def _clean_food_segment(raw: str, catalog: List[Dict[str, Any]]) -> str:
    """把份量旁边切出来的片段清洗成食物名；清洗不出返回空串。

    顺序是"先原样、再逐层去尾/去首噪声"，每一步都要求清洗结果仍能被识别，
    因此不会为了迁就噪声词把"午餐肉"剥成"肉"。
    """
    seg = (raw or "").strip()
    if not seg:
        return ""
    seg = _cut_at_inner_stop(seg)
    variants: List[str] = []
    for base in [seg] + _food_tail_variants(seg):
        for v in (base, _strip_food_lead(base)):
            if v and v not in variants:
                variants.append(v)
    for v in variants:
        if _looks_like_food(v, catalog):
            return v
    return ""


def _food_segment_after(text: str, start: int) -> str:
    """份量之后紧邻的汉字片段（最多 8 字，遇连词/标点截断）。"""
    tail = text[start:]
    m = re.match(r"[\u4e00-\u9fff]{1,12}", tail)
    if not m:
        return ""
    seg = m.group(0)
    stop = _FOOD_STOP_RE.search(seg)
    if stop:
        seg = seg[:stop.start()]
    return seg[:8]


def _food_segment_before(text: str, start: int) -> str:
    """份量之前紧邻的汉字片段（"馒头100克""馒头两个"这类语序）。"""
    head = text[:start]
    m = re.search(r"[\u4e00-\u9fff]+$", head)
    if not m:
        return ""
    seg = m.group(0)
    # 连词之后、以及最后一个餐次/日期词之后，才是紧邻份量的食物名
    begin = 0
    for stop in _FOOD_STOP_RE.finditer(seg):
        begin = stop.end()
    for w in _FOOD_INNER_STOP_WORDS:
        idx = seg.rfind(w)
        if idx >= 0:
            begin = max(begin, idx + len(w))
    # 保留稍长的窗口：前片段里还夹着"帮我记一下/吃了"这类动词，
    # 需要先让清洗逻辑剥掉，不能在这里就按 8 字截断
    return seg[begin:][-20:]


def _extract_food_name(text: str, match, catalog: List[Dict[str, Any]]) -> str:
    """从一个份量命中处切出食物名：先看份量后面，再看份量前面。"""
    name = _clean_food_segment(_food_segment_after(text, match.end()), catalog)
    if name:
        return name
    return _clean_food_segment(_food_segment_before(text, match.start()), catalog)


def _is_food_name(name: str) -> bool:
    """兜底判断这段文本能不能当食物名（docs/207）。

    只做结构性约束：长度 2~8、不含动词/时间等噪声字。不再要求收尾字命中
    白名单——那正是"馒头/包子/香蕉/橙子"被判"无法记录"的根因。放宽这里
    只会让"库里找不到"的食物被点名，不会凭空写库。
    """
    if not name or not (2 <= len(name) <= 8):
        return False
    return not _FOOD_BAD_RE.search(name)


def _parse_meal_type(text: str) -> str:
    m = _DIET_MEAL_RE.search(text)
    if m:
        return _MEAL_CANON.get(m.group(0), "未分类")
    m = _DIET_TIME_RE.search(text)
    if m:
        return _MEAL_CANON.get(m.group(0), "未分类")
    return "未分类"


# ---- 食物库解析（带 TTL 缓存；只读连接器，失败不阻断主链路）----
_FOOD_CATALOG_TTL_SEC = 600
_food_catalog: Optional[List[Dict[str, Any]]] = None
_food_catalog_at = 0.0
_food_catalog_failed_at = 0.0


def _strip_brackets(name: str) -> str:
    return re.sub(r"[（(][^)）]*[)）]", "", name or "").strip()


def _load_food_catalog(force: bool = False) -> List[Dict[str, Any]]:
    """加载食物库（food_id/name/calorie）。

    为什么放在这里：提议卡要先告诉用户"将要写入哪个食物"。解析不到就退回
    普通问答（不提议），解析不唯一则把候选交给用户选。缓存 10 分钟，
    失败 30 秒内不重试，避免每条消息都打超时。
    """
    global _food_catalog, _food_catalog_at, _food_catalog_failed_at
    import time as _time
    now = _time.time()
    if not force:
        if _food_catalog is not None and now - _food_catalog_at < _FOOD_CATALOG_TTL_SEC:
            return _food_catalog
        if _food_catalog_failed_at and now - _food_catalog_failed_at < 30:
            return _food_catalog or []
    try:
        from agent import data_tools
        rows = data_tools.foods() or []
    except Exception:
        rows = []
    if rows:
        catalog: List[Dict[str, Any]] = []
        for row in rows:
            try:
                food_id = int(row.get("food_id"))
            except (TypeError, ValueError):
                continue
            name = str(row.get("food_name") or "").strip()
            if not name:
                continue
            calorie = row.get("calorie")
            category = str(row.get("food_category") or "").strip()
            catalog.append({"food_id": food_id, "food_name": name,
                            "calorie": calorie,
                            "food_category": category or None})
        if catalog:
            _food_catalog = catalog
            _food_catalog_at = now
            _food_catalog_failed_at = 0.0
            return catalog
    _food_catalog_failed_at = now
    return _food_catalog or []


def _bracket_aliases(name: str) -> List[str]:
    """食物名括号里的写法（如「土豆(马铃薯)」中的「马铃薯」）——数据自带的别名。"""
    return [s.strip() for s in re.findall(r"[（(]([^)）]*)[)）]", name or "") if s.strip()]


# 匹配层级权重：完全同名 > 去括号同名 > 前缀 > 包含 > 别名 > 反包含。
# 权重只用于候选排序；是否"唯一到可以直接写入"仍由 _resolve_food 的层级决定。
_MATCH_WEIGHTS = {
    "exact": 100,
    "bracket_exact": 95,
    "prefix": 80,
    "contains": 60,
    "alias": 55,
    "contains_reverse": 50,
}
_MATCH_LABELS = {
    "exact": "精确匹配",
    "bracket_exact": "括号同名",
    "prefix": "前缀匹配",
    "contains": "名称包含",
    "alias": "别名匹配",
    "contains_reverse": "名称包含",
}

# 库名括号里的状态词（"鸡蛋(煮)" → "煮"），用于同名候选的区分展示。
_CAND_STATE_WORDS = (
    "蒸", "煮", "炒", "炸", "煎", "烤", "炖", "卤", "拌", "生", "熟", "白灼",
)


def _match_kind(query: str, name: str) -> Optional[str]:
    """输入名与库名的匹配层级；无任何关系返回 None。"""
    if not query or not name:
        return None
    if name == query:
        return "exact"
    if _strip_brackets(name) == query:
        return "bracket_exact"
    if name.startswith(query):
        return "prefix"
    if query in name:
        return "contains"
    for alias in _bracket_aliases(name):
        if alias == query or query in alias or (len(alias) >= 2 and alias in query):
            return "alias"
    if len(name) >= 2 and name in query:
        return "contains_reverse"
    return None


def _candidate_state(name: str) -> str:
    """从库名的括号写法里取状态词（"鸡蛋(煮)" → "煮"）。"""
    for alias in _bracket_aliases(name):
        if any(word in alias for word in _CAND_STATE_WORDS):
            return alias
    return ""


# 明确说了克重的单位：这类不需要"估算确认"，也不能标成估算。
_STATED_UNITS = ("g", "克", "kg", "千克")


def _variant_options(food: str,
                     catalog: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """同一食物的生熟/品种条目（库名形如「鸡蛋(全,煮)」「米饭(熟)」）。

    只在库里有带状态词的括号条目时提供，供用户可选切换；不选就按通用条目
    记录，不替用户猜生熟。
    """
    base = (food or "").strip()
    if not base:
        return []
    out: List[Dict[str, Any]] = []
    for row in catalog:
        name = str(row.get("food_name") or "")
        if not name or name == base or _strip_brackets(name) != base:
            continue
        state = _candidate_state(name)
        if not state:
            continue
        out.append({"food_id": row.get("food_id"), "food_name": name,
                    "state": state})
        if len(out) >= 5:
            break
    return out


def _fmt_qty(num: Optional[float]) -> str:
    if num is None:
        return ""
    return str(int(num)) if float(num).is_integer() else str(num)


def _estimate_basis(num: Optional[float], unit: str, food: str,
                    grams: int) -> str:
    """估算依据：让用户看到"按什么折算"，而不是只看到一个克数。"""
    if unit in ("ml", "毫升"):
        return f"按 1{unit}≈1g 近似折算"
    per: Optional[float] = None
    if unit in ("个", "只", "颗", "粒"):
        per = ITEM_GRAM_PER_UNIT.get(food)
    per = per or UNIT_TO_GRAMS.get(unit)
    if per:
        return f"按 1{unit}≈{_fmt_qty(per)}g 折算"
    return f"按常见份量折算为 {grams}g"


def _decorate_candidates(cands: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """给候选补可区分字段；同名候选把区分信息拼进展示名（docs/207）。

    背景（docs/201 D4）："红薯"在库里有两条同名记录，卡片只渲染
    ``food_name`` 与 ``calorie``，两条文案完全一样，用户只能盲选。
    这里给每个候选带出 ``food_category``/``state``/``label``；**同名**时把
    ``food_name`` 换成带类别与编号的展示名（前端本来就渲染 food_name，
    因此无需改前端），非同名候选的文案保持原样。
    """
    counts: Dict[str, int] = {}
    for c in cands:
        name = str(c.get("food_name") or "")
        counts[name] = counts.get(name, 0) + 1
    for c in cands:
        name = str(c.get("food_name") or "")
        state = _candidate_state(name)
        c["state"] = state or None
        if counts.get(name, 0) > 1:
            parts = [str(c.get("food_category") or "").strip(), state,
                     f"编号 {c.get('food_id')}"]
            detail = " · ".join(p for p in parts if p)
            c["label"] = f"{name}（{detail}）" if detail else name
            c["food_name"] = c["label"]
        else:
            c["label"] = name
    return cands


def _rank_candidates(query: str,
                     rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按匹配层级降序、同层级按 food_id 升序排列；按 food_id 去重并限 5 条。

    排序不改变"候选必须由用户选"的语义——它只把最像的那条放到最前面。
    同层级用 food_id 而不是库返回顺序做次序，保证同一输入每次得到同样的
    候选顺序（docs/207：顺序稳定可复现）。
    """
    scored: List[Tuple[int, int, int, Dict[str, Any]]] = []
    for order, row in enumerate(rows):
        kind = _match_kind(query, str(row.get("food_name") or ""))
        try:
            food_id = int(row.get("food_id"))
        except (TypeError, ValueError):
            food_id = 0
        scored.append((_MATCH_WEIGHTS.get(kind or "", 0), food_id, order, row))
    scored.sort(key=lambda t: (-t[0], t[1], t[2]))

    seen, out = set(), []
    for _, _, _, row in scored:
        fid = row.get("food_id")
        if fid in seen:
            continue
        seen.add(fid)
        canonical = row.get("food_name")
        out.append({"food_id": fid, "food_name": canonical,
                    "canonical_name": canonical,
                    "calorie": row.get("calorie"),
                    "food_category": row.get("food_category")})
        if len(out) >= 5:
            break
    return _decorate_candidates(out)


def _resolve_food(name: str,
                  catalog: List[Dict[str, Any]]) -> Tuple[Optional[int], List[Dict[str, Any]], str]:
    """食物名 → (food_id, candidates, match)。

    - 精确同名且唯一 → 直接解析；
    - 精确同名多条 / 去括号同名 / 前缀·包含·别名匹配 → 全部作为候选，
      **不替用户选**（候选已按相似度排序）；
    - 无任何匹配 → (None, [], "not_found")，调用方通报"哪一条卡住了"。
    """
    q = (name or "").strip()
    if not q:
        return None, [], "not_found"

    exact = [f for f in catalog if f["food_name"] == q]
    if len(exact) == 1:
        return exact[0]["food_id"], [], "exact"
    if exact:
        return None, _rank_candidates(q, exact), "candidates"

    clean = _strip_brackets(q)
    if clean and clean != q:
        clean_exact = [f for f in catalog if _strip_brackets(f["food_name"]) == clean]
        if len(clean_exact) == 1:
            return clean_exact[0]["food_id"], [], "bracket_exact"
        if clean_exact:
            return None, _rank_candidates(clean, clean_exact), "candidates"

    fuzzy = [f for f in catalog if _match_kind(q, str(f.get("food_name") or ""))]
    if fuzzy:
        return None, _rank_candidates(q, fuzzy), "candidates"
    return None, [], "not_found"


def _catalog_name(catalog: List[Dict[str, Any]], food_id: int) -> str:
    for f in catalog:
        if f.get("food_id") == food_id:
            return str(f.get("food_name") or "")
    return ""


def validate_diet_items(items: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """确认阶段：逐条校验并用食物库补全 food_id。

    任何一条不通过都返回错误列表，调用方据此**整批拒绝**——不写一半。
    错误文案带序号与食物名，用户能直接看出是哪一条卡住了。
    """
    catalog = _load_food_catalog()
    known_ids = {f.get("food_id") for f in catalog}
    normalized: List[Dict[str, Any]] = []
    errors: List[str] = []
    for idx, raw in enumerate(items or [], start=1):
        if not isinstance(raw, dict):
            errors.append(f"第 {idx} 条格式无效")
            continue
        name = str(raw.get("food_name") or "").strip()
        if not name:
            errors.append(f"第 {idx} 条缺少食物名称")
            continue
        try:
            weight = int(raw.get("eat_weight"))
        except (TypeError, ValueError):
            weight = 0
        if weight <= 0 or weight > 5000:
            errors.append(f"第 {idx} 条「{name}」份量无效（需 1~5000 克）")
            continue

        food_id = raw.get("food_id")
        if food_id is not None:
            try:
                food_id = int(food_id)
            except (TypeError, ValueError):
                food_id = 0
            if food_id <= 0:
                errors.append(f"第 {idx} 条「{name}」食物编号无效")
                continue
            if catalog and food_id not in known_ids:
                errors.append(f"第 {idx} 条「{name}」选定的食物不在食物库中")
                continue
        else:
            if not catalog:
                errors.append(f"第 {idx} 条「{name}」尚未选定食物，且食物库暂不可用")
                continue
            food_id, candidates, _ = _resolve_food(name, catalog)
            if candidates:
                names = "、".join(str(c.get("food_name")) for c in candidates[:3])
                errors.append(
                    f"第 {idx} 条「{name}」有 {len(candidates)} 个候选尚未选定（{names}）")
                continue
            if not food_id:
                errors.append(f"第 {idx} 条「{name}」在食物库中找不到")
                continue

        # 来源只做审计标注，不参与重量计算：区分"估算值"与"用户指定值"，
        # 缺失时如实记 unspecified，绝不默认成用户亲口确认。
        source = str(raw.get("weight_source") or "").strip()
        if source not in ("estimated", "stated", "user", "unspecified"):
            source = "unspecified"
        normalized.append({"food_name": name, "food_id": food_id,
                           "eat_weight": weight, "weight_source": source,
                           **_display_fields(raw)})
    return normalized, errors


def _display_fields(raw: Dict[str, Any]) -> Dict[str, Any]:
    """保留确认卡/角色详情要用的展示字段，避免校验后只剩克重。

    只有克重参与写库；原始数量、单位、估算依据、变体选项不参与任何计算，
    但确认卡要显示"2个≈100g（估算）"并允许改重量/选生熟，丢了就只能显示
    "鸡蛋 100g"（本轮用户反馈的直接原因）。
    """
    keep = ("amount_text", "unit", "weight_basis", "variants",
            "match", "match_label", "candidates",
            "needs_portion_confirm", "portion_options")
    return {key: raw.get(key) for key in keep if key in raw}


def _detect_diet_intent(text: str,
                        today: Optional[date] = None) -> Optional[Dict[str, Any]]:
    if not _DIET_AMOUNT_RE.search(text):
        return None  # 没有份量 → 不提议（不替用户估克重）
    if not re.search(r"(吃|喝)", text):
        return None  # 没有吃/喝语义 → 不是饮食记录

    matches = list(_DIET_AMOUNT_RE.finditer(text))
    catalog = _load_food_catalog()
    # (食物名, 数量, 单位, 折算结果)：折算结果里可能是"需用户确认"。
    entries: List[Tuple[str, Optional[float], str, Dict[str, Any]]] = []
    unnamed: List[Tuple[str, int]] = []
    for m in matches:
        num = _parse_amount_number(m.group("num"))
        unit = m.group("unit")
        # 食物名先从份量后面切；后面没有再看份量前面（"馒头100克"）。
        # 能不能算食物名由食物库匹配决定，兜底只做结构性判断（docs/207）。
        food = _extract_food_name(text, m, catalog)
        if not food:
            unnamed.append((m.group(0), 0))
            continue
        portion = _diet_portion(num, unit, food)
        if portion["grams"] is None and not portion["needs_confirm"]:
            continue  # 份量本身不可换算（0/超量）→ 不提议这条
        if any(f == food for f, *_ in entries):
            continue  # 同一食物重复出现只记一条，避免重复写库
        entries.append((food, num, unit, portion))

    if not entries and not unnamed:
        return None

    record_date = _parse_record_date(text, today=today)
    if not record_date:
        return None
    meal_type = _parse_meal_type(text)
    when_label = _when_label(record_date, today=today)

    items: List[Dict[str, Any]] = []
    blocked: List[Dict[str, Any]] = []
    for food, num, unit, portion in entries:
        food_id, candidates, match = _resolve_food(food, catalog)
        stated = unit in _STATED_UNITS
        pending_portion = bool(portion["needs_confirm"])
        item: Dict[str, Any] = {
            "food_name": food,
            "eat_weight": None if pending_portion else portion["grams"],
            "match": match,
            "match_label": _match_label(match, candidates),
            # 估算来源必须随提议一起下发，卡片才能显示"2个≈100g（估算）"，
            # 用户没改时也仍然看得出这是折算值而不是亲口报的克重。
            "amount_text": f"{_fmt_qty(num)}{unit}",
            "unit": unit,
            "weight_source": "estimated",
        }
        if pending_portion:
            # 份量口径不可唯一确定：把依据与可选项交给用户在卡上选/填，
            # 不在后端静默取值，也不把候选克重写进任务摘要。
            item["needs_portion_confirm"] = True
            item["weight_basis"] = portion["basis"]
            if portion["options"]:
                item["portion_options"] = portion["options"]
        elif stated:
            item["weight_source"] = "stated"
        if not stated and not pending_portion:
            item["weight_basis"] = _estimate_basis(num, unit, food,
                                                   portion["grams"])
        elif stated and portion["basis"]:
            item["weight_basis"] = portion["basis"]
        variants = _variant_options(food, catalog)
        if variants:
            item["variants"] = variants
        if food_id is not None:
            item["food_id"] = food_id
            matched_name = _catalog_name(catalog, food_id)
            if matched_name and matched_name != food:
                item["matched_name"] = matched_name
        if candidates:
            item["candidates"] = candidates
        items.append(item)
        if food_id is None and not candidates:
            blocked.append({"item": len(items), "food_name": food,
                            "message": f"「{food}」在食物库中找不到"})

    for amount_text, _ in unnamed:
        items.append({
            "food_name": "",
            "eat_weight": None,
            "match": "not_found",
            "match_label": "未识别食物",
        })
        blocked.append({
            "item": len(items),
            "food_name": "",
            "message": f"「{amount_text}」后面没有识别到食物名",
        })

    if not items:
        return None

    summary_parts = [_diet_item_summary(it) for it in items]
    summary = f"{meal_type} · {when_label}：" + "；".join(summary_parts)
    pending = sum(1 for it in items if it.get("candidates"))
    if pending:
        summary += f"；{pending} 条食物待选择"
    pending_portion = sum(1 for it in items if it.get("needs_portion_confirm"))
    if pending_portion:
        # 不同食物的依据不同（面包 50g/包、牛奶杯型三档），摘要只报数量，
        # 具体克重与口径写在每条的 weight_basis / portion_options 里。
        summary += f"；{pending_portion} 条份量待确认，请先选口径或填写克重"

    proposal: Dict[str, Any] = {
        "connector": "diet_add",
        "params": {
            "eat_date": record_date,
            "meal_type": meal_type,
            "client_token": _new_client_token(),
        },
        "items": items,
        "summary": summary,
        "impact": _diet_impact(items, meal_type, when_label),
    }
    if blocked:
        stuck = "、".join(
            (f"第 {b['item']} 条「{b['food_name']}」" if b["food_name"]
             else f"第 {b['item']} 条") for b in blocked)
        proposal["blocked"] = blocked
        proposal["impact"] = (f"本次不会写入任何记录：{stuck}未能确认是哪种食物；"
                              f"请补充更准确的名称后再说一次")
    return proposal


def _match_label(match: str, candidates: List[Dict[str, Any]]) -> str:
    if match == "candidates":
        return f"{len(candidates)} 个候选待选"
    return _MATCH_LABELS.get(match, "未找到")


def _diet_item_summary(item: Dict[str, Any]) -> str:
    """单条明细的反馈文案：份量（含估算来源） + 匹配情况。"""
    name = str(item.get("food_name") or "未识别食物")
    weight = item.get("eat_weight")
    label = str(item.get("match_label") or "")
    matched = str(item.get("matched_name") or "")
    if isinstance(weight, int):
        amount_text = str(item.get("amount_text") or "")
        if item.get("weight_source") == "estimated" and amount_text:
            amount = f"{amount_text}≈{weight}g（估算）"
        else:
            amount = f"{weight}g"
    else:
        amount = "份量待确认"
    if matched and matched != name:
        return f"{name} {amount}（{label}→{matched}）"
    return f"{name} {amount}（{label}）"


def _diet_impact(items: List[Dict[str, Any]], meal_type: str, when_label: str) -> str:
    def one(it: Dict[str, Any]) -> str:
        if not it.get("food_name"):
            return "一条未识别食物"
        if it.get("needs_portion_confirm"):
            return f"{it['food_name']} 份量待确认"
        if (it.get("weight_source") == "estimated" and it.get("amount_text")
                and it.get("eat_weight") is not None):
            return (f"{it['food_name']} {it['amount_text']}"
                    f"≈{it['eat_weight']}g（估算）")
        if it.get("eat_weight") is None:
            return f"{it['food_name']} 份量待确认"
        return f"{it['food_name']} {it['eat_weight']}g"

    parts = "、".join(one(it) for it in items)
    estimated = sum(1 for it in items if it.get("weight_source") == "estimated")
    pending_portion = sum(1 for it in items if it.get("needs_portion_confirm"))
    hint = "；其中估算克重已标注，可在确认前直接修改" if estimated else ""
    if pending_portion:
        hint += "；份量未定的条目需先选口径或填克重，未确认不会保存"
    return (f"将新增 {len(items)} 条饮食明细（{meal_type} · {when_label}）：{parts}，"
            f"可在「饮食记录」中修改或删除{hint}")


def _when_label(record_date: str, today: Optional[date] = None) -> str:
    today = today or date.today()
    try:
        d = date.fromisoformat(record_date)
    except ValueError:
        return record_date
    delta = (today - d).days
    if delta == 0:
        return "今天"
    if delta == 1:
        return "昨天"
    if delta == 2:
        return "前天"
    return record_date
