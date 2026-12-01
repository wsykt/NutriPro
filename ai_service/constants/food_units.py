"""食物单位换算共享常量

统一 NLU 解析、语音解析、食物审核三个模块的单位/重量映射，
避免多处重复定义导致维护不一致。

校准依据（2026-10-16 对照生活常态复核）
---------------------------------------
- 所有数值以**可食部/常见单次分量**为准（去壳、可食部位），单位克(g)。
- 优先采用中国居民日常膳食中"一个/一碗/一瓶"的**最常见规格**，而非极值。
- 例：市售 PET 饮料瓶几乎都是 500ml（可乐/水/茶），故 ``瓶`` 取 500；
  ``罐`` 指易拉罐（可乐/啤酒）取 330。此前两值同为 330 是笔误，已更正。
- 水果"个"重取中等果径；大果（柚子/芒果/火龙果）单独给值。
- 生重与熟重区分：米饭/粥/面条为熟重，土豆/红薯为生重。
- "片"**不设全局值**（2026-11-30，docs/330）：一片的重量随食物与包装差 2~10 倍，
  统一按 15g 折算等于替用户猜。按食物登记的折算见 ``PORTION_BASIS``，
  未登记一律返回"需用户确认"，不再退回某个通用克重。
"""

# ==============================================================
# 自然语言单位 → 克 换算
# ==============================================================
UNIT_TO_GRAMS = {
    "碗": 200,       # 通用碗（熟重，米饭/菜混用时的中值；更精确见 MEASURE_WORDS_MAP 的 一碗饭/面/粥）
    "大碗": 350,
    "小碗": 150,
    "杯": 250,       # 马克杯液体 ≈ 250ml ≈ 250g
    "小杯": 150,
    "大杯": 350,
    "个": 50,        # 通用默认，具体食物会被 ITEM_GRAM_PER_UNIT 覆盖
    "小个": 30,
    "大个": 80,
    "根": 75,        # 通用（香蕉/黄瓜/油条混用中值；精确见 MEASURE_WORDS_MAP）
    "条": 100,       # 鱼/整条
    # "片" 刻意不在此表：原值 15 是全食物共用兜底，全麦面包因此被算成 15g。
    # 现在只有 PORTION_BASIS 里按食物登记的口径；没登记就是"需确认"（docs/330）。
    "块": 50,        # 通用（蛋糕/豆腐混用中值；精确见 FOOD_DEFAULT_WEIGHT）
    "勺": 10,
    "汤勺": 15,
    "茶匙": 5,
    "盒": 250,
    "瓶": 500,       # 市售 PET 饮料瓶（水/可乐/茶）标准 500ml，非 330
    "罐": 330,       # 易拉罐（可乐/啤酒）330ml
    "包": 100,
    "袋": 100,
    "份": 150,
    "盘": 250,
}

# ==============================================================
# 特殊食物 "个" 单位重量覆盖（克/个，均为可食部常见中等规格）
# ==============================================================
ITEM_GRAM_PER_UNIT = {
    "鸡蛋": 50,
    "水煮蛋": 50,
    "鸭蛋": 70,
    "鹌鹑蛋": 10,
    "包子": 80,
    "馒头": 100,
    "面包": 50,
    "粽子": 150,
    "饺子": 20,
    "馄饨": 15,
    "汤圆": 20,
    "鸡腿": 120,
    "鸡翅": 50,
    "鸡爪": 30,
    "橘子": 100,
    "橙子": 150,
    "苹果": 200,
    "梨": 200,
    "香蕉": 120,
    "桃子": 200,
    "猕猴桃": 80,
    "芒果": 250,
    # —— 2026-10-16 补充的常见果蔬/蛋白（口语高频）——
    "西红柿": 200,    # 中等番茄
    "番茄": 200,      # 别名
    "土豆": 150,      # 中等马铃薯（生重）
    "红薯": 200,      # 中等红薯（生重）
    "玉米": 200,      # 一根玉米可食部
    "草莓": 20,       # 一颗草莓
    "牛油果": 200,    # 一个牛油果
    "火龙果": 300,    # 一个火龙果
    "柚子": 500,      # 一个柚子（可食部）
    "荔枝": 20,       # 一颗荔枝（去壳）
    "鸡胸肉": 150,    # 一块鸡胸肉
    "鱼": 200,        # 一条/块鱼（可食部）
}

# ==============================================================
# 量词短语 → 克 换算（语音解析用）
# ==============================================================
MEASURE_WORDS_MAP = {
    # 注：不再放 "一个/一根/一块…":1 这类"计数=1"占位——它们被 _fill_weight_by_quantity
    # 当成克重会导致"一根油条=1克"；通用单位统一走 UNIT_TO_GRAMS（个=50 等）。
    "一杯": 250, "一瓶": 500, "一盒": 200, "一罐": 330, "一听": 330,
    "一碗": 200, "一小碗": 120, "半碗": 100, "一大碗": 300,
    "一份": 150, "一小份": 100, "一大份": 200,
    "一盘": 250, "半盘": 125, "一小盘": 150,
    "一勺": 15, "一小勺": 10, "半勺": 7, "一大勺": 20,
    "一小块": 50, "一点点": 50, "少许": 30, "适量": 100,
    "一个拳头大小": 150, "半个拳头大小": 75,
    # "一片X" 不在此定价（2026-11-30，docs/330）：原先 一片面包=40 / 一片吐司=40 /
    # 一片肉=30 既与"全麦面包 50g/包、1片=50g 或 25g 由用户选"冲突，也属于静默猜值。
    # 现在一律走 PORTION_BASIS 的登记口径，未登记就留空重量请用户填。
    "一根香蕉": 100, "一根玉米": 200, "一根黄瓜": 200,
    "一块肉": 100, "一块蛋糕": 50, "一块面包": 50,
    # —— 2026-10-16 补充的口语高频短语（熟重/生重已区分）——
    "一碗饭": 200, "一碗米饭": 200,            # 一碗熟米饭可食部（与 UNIT_TO_GRAMS 碗=200 一致）
    "一碗面": 250, "一碗面条": 250,            # 带汤面条一碗
    "一碗粥": 300, "一碗稀饭": 300,            # 粥含水多，整碗更重
    "一碗汤": 250,
    "一根油条": 60, "一个油条": 60,
    "一瓶水": 500, "一瓶可乐": 500, "一瓶啤酒": 500,
    "一块豆腐": 400,                          # 一盒/块老豆腐
    "一把青菜": 100, "一把菠菜": 100, "一把菜": 100,
    "一把坚果": 30, "一小把": 30, "一小把坚果": 30,
    "一串葡萄": 200, "一把葡萄": 100,
    "一个草莓": 20, "一颗草莓": 20,
    "一个牛油果": 200, "一个火龙果": 300, "一个柚子": 500,
    "一个土豆": 150, "一个红薯": 200, "一个西红柿": 200,
    "一块鸡胸肉": 150, "一条鱼": 200,
}

# ==============================================================
# 食物默认重量（克）（语音解析用）
# ==============================================================
FOOD_DEFAULT_WEIGHT = {
    "鸡蛋": 50, "鸭蛋": 70, "鹌鹑蛋": 10, "苹果": 200, "馒头": 100, "包子": 80,
    "牛奶": 250, "豆浆": 300, "酸奶": 200, "果汁": 250, "咖啡": 350, "奶茶": 500,
    "米饭": 200, "粥": 300, "面条": 200, "米粉": 200, "馄饨": 200, "饺子": 200,
    "香蕉": 100, "玉米": 200, "黄瓜": 200, "胡萝卜": 150, "西红柿": 200, "土豆": 150,
    "面包": 80, "蛋糕": 100, "饼干": 30, "汉堡": 250, "三明治": 150,
    "橘子": 80, "橙子": 200, "梨": 200, "桃子": 150, "西瓜": 300, "葡萄": 100,
    "鸡胸肉": 150, "鸡腿": 100, "排骨": 100, "鱼": 200, "虾": 100,
    "豆腐": 200, "鸡蛋羹": 200, "炒饭": 250, "炒面": 250, "火锅": 500,
    "薯片": 50, "巧克力": 50, "坚果": 30, "冰淇淋": 150,
    # —— 2026-10-16 补充（与 ITEM_GRAM_PER_UNIT / MEASURE_WORDS_MAP 保持一致）——
    "番茄": 200, "红薯": 200, "草莓": 20, "牛油果": 200, "火龙果": 300,
    "柚子": 500, "荔枝": 20, "猕猴桃": 80, "芒果": 250,
}

# ==============================================================
# 自然份量按食物/类别细分（片 / 杯）
# --------------------------------------------------------------
# 背景：``UNIT_TO_GRAMS["片"]=15`` 曾是所有食物共用的兜底，全麦面包因此被
# 算成 15g 并真实落库（meal 746/748）。2026-11-30 起该全局值已删除（docs/330），
# ``片`` 只认本表按食物登记的口径：
# - 有包装规格的（面包常见 50g/包）给出多个常见折算口径，由用户选；
# - 只有唯一常见规格时才直接折算；
# - 找不到依据时宁可不给克重（needs_confirm），也不编一个看似合理的数。
# 本表只服务饮食写回提议，不改既有餐次数据，也不改任何数据表结构。
# ==============================================================

PORTION_BASIS = (
    {
        "id": "bread",
        # 只收“按包/片售卖、常见 50g 一包”的面包；贝果、法棍、欧包、列巴
        # 常见规格差异大，命中不了就落到“需确认”，不套用 50g/包。
        "food_keywords": ("面包", "吐司", "餐包", "汉堡胚"),
        "units": ("片",),
        "pack_grams": 50,
        "pack_label": "一包 50g（市售全麦面包常见规格）",
        "options": (
            {"grams": 50, "label": "一包 50g 算 1 片（1 片 = 50g）"},
            {"grams": 25, "label": "一包 50g 算 2 片（1 片 = 25g）"},
        ),
    },
    {
        "id": "milk",
        # 只收牛奶/羊奶；豆浆、酸奶、奶昔、拿铁的一“杯”没有统一规格，
        # 交给“需确认”，不借用牛奶杯型。
        "food_keywords": ("牛奶", "羊奶"),
        "units": ("杯",),
        "pack_label": "杯型不统一：常见小杯 150ml、马克杯 250ml、大杯 350ml",
        "options": (
            {"grams": 150, "label": "小杯 150ml ≈ 150g"},
            {"grams": 250, "label": "常规马克杯 250ml ≈ 250g"},
            {"grams": 350, "label": "大杯 350ml ≈ 350g"},
        ),
    },
)


def portion_basis(food_name: str, unit: str):
    """按食物关键词 + 单位查自然份量依据；没有就返回 None（不猜）。"""

    name = (food_name or "").strip()
    u = (unit or "").strip()
    if not name or not u:
        return None
    for basis in PORTION_BASIS:
        if u not in basis["units"]:
            continue
        if any(keyword in name for keyword in basis["food_keywords"]):
            return basis
    return None


def single_item_grams(food_name: str, unit: str):
    """「个/只/颗/粒/枚」且食物有单一常见规格时返回克/个，否则 None。"""

    if (unit or "").strip() not in ("个", "只", "颗", "粒", "枚"):
        return None
    return ITEM_GRAM_PER_UNIT.get((food_name or "").strip())


# ==============================================================
# 常见食物热量参考（kcal/100g 或 kcal/100ml）
# ==============================================================
FOOD_CALORIE_PER_100G = {
    "红烧肉": 350, "五花肉": 500, "猪蹄": 260, "回锅肉": 380,
    "西兰花": 34, "菠菜": 28, "白菜": 20, "生菜": 15,
    "西红柿": 20, "黄瓜": 16, "胡萝卜": 41, "豆角": 30,
    "鸡蛋": 144, "鸭蛋": 180, "鹌鹑蛋": 160,
    "牛奶": 54, "酸奶": 72, "豆浆": 16,
    "米饭": 116, "面条": 110, "馒头": 221, "小米粥": 46,
    "燕麦": 367, "糙米": 348, "红薯": 90,
    "鸡胸肉": 133, "鸡腿": 181, "牛肉": 125, "猪肉": 143,
    "三文鱼": 139, "虾仁": 48, "鱼肉": 100,
    "苹果": 54, "香蕉": 93, "橙子": 48, "西瓜": 26,
}

BEVERAGE_CALORIE_PER_100ML = {
    "奶茶": 70, "可乐": 43, "果汁": 45, "咖啡": 5,
    "啤酒": 32, "红酒": 70, "雪碧": 42, "能量饮料": 45,
}

# ==============================================================
# 换算可信度与假设码（营养计算可追溯）
# ==============================================================
# 背景：本文件里的 UNIT_TO_GRAMS / ITEM_GRAM_PER_UNIT / MEASURE_WORDS_MAP
# 都是"常见规格估算"，不是逐条实测。此前它们被当成确定值直接参与热量折算，
# 结果既不可复算、也无法说明误差来源。下面这层元数据只做标注，不改任何既有数值，
# 因此不影响现有调用方的行为。

CONFIDENCE_EXACT = "exact"
CONFIDENCE_APPROXIMATE = "approximate"
CONFIDENCE_UNRESOLVED = "unresolved"

CODE_SERVING_ESTIMATE = "SERVING_ESTIMATE"
CODE_ITEM_ESTIMATE = "ITEM_GRAM_PER_UNIT"
CODE_ML_TO_G_ASSUMED_1_TO_1 = "ML_TO_G_ASSUMED_1_TO_1"
CODE_DENSITY_TABLE = "DENSITY_TABLE"
CODE_UNIT_UNRECOGNIZED = "UNIT_UNRECOGNIZED"
# 「片」这类没有全局值、只能按食物登记的单位：登记了唯一口径 → PORTION_BASIS，
# 没登记或存在多个常见口径 → 需用户确认，绝不退回通用克重（docs/330）。
CODE_PORTION_BASIS = "PORTION_BASIS"
CODE_PORTION_NEEDS_CONFIRM = "PORTION_NEEDS_CONFIRM"

# 常见液体密度（g/ml），工程估算；仅供显式标注的 ml→g 换算。
LIQUID_DENSITY_G_PER_ML = {
    "牛奶": 1.03, "羊奶": 1.03, "豆浆": 1.03, "果汁": 1.05,
    "可乐": 1.04, "啤酒": 1.01, "食用油": 0.92, "花生油": 0.92,
    "橄榄油": 0.92, "香油": 0.92, "酱油": 1.15, "生抽": 1.15,
    "香醋": 1.01, "醋": 1.01, "蜂蜜": 1.42, "水": 1.00,
}


def unit_to_grams(unit: str, quantity: float, food_name: str = "") -> dict:
    """把「数量 + 单位」换算成克，并给出可信度与假设码。

    返回 ``{"grams": float|None, "confidence": str, "assumption": str|None}``：
    - g/克、kg/千克 → exact；
    - ml/毫升 → 有密度则按密度换算（approximate），没有密度则**显式**按 1:1
      近似并返回 ``ML_TO_G_ASSUMED_1_TO_1``，不再隐式默认；
    - 片 → 只认 ``PORTION_BASIS`` 里该食物的登记口径：唯一口径直接折算，
      没登记或存在多个常见口径返回 grams=None + ``PORTION_NEEDS_CONFIRM``；
    - 个/碗/杯等 → 按 UNIT_TO_GRAMS / ITEM_GRAM_PER_UNIT 估算（approximate）；
    - 认不出的单位 → grams=None，绝不退化成某个默认克重。
    """
    if quantity is None or quantity <= 0:
        return {"grams": None, "confidence": CONFIDENCE_UNRESOLVED,
                "assumption": CODE_UNIT_UNRECOGNIZED}
    u = (unit or "").strip().lower()
    if u in ("g", "克", "克重"):
        return {"grams": float(quantity), "confidence": CONFIDENCE_EXACT, "assumption": None}
    if u in ("kg", "千克", "公斤"):
        return {"grams": float(quantity) * 1000.0, "confidence": CONFIDENCE_EXACT, "assumption": None}
    if u in ("ml", "毫升"):
        density = _density_for(food_name)
        if density is None:
            return {"grams": float(quantity), "confidence": CONFIDENCE_APPROXIMATE,
                    "assumption": CODE_ML_TO_G_ASSUMED_1_TO_1}
        return {"grams": float(quantity) * density, "confidence": CONFIDENCE_APPROXIMATE,
                "assumption": CODE_DENSITY_TABLE}
    name = (food_name or "").strip()
    if u == "片":
        # 一片的重量随食物/包装变化：只认按食物登记的口径，未登记不退回通用值。
        basis = portion_basis(name, u)
        options = [float(opt["grams"]) for opt in (basis or {}).get("options") or ()]
        if len(options) == 1:
            return {"grams": float(quantity) * options[0],
                    "confidence": CONFIDENCE_APPROXIMATE,
                    "assumption": CODE_PORTION_BASIS}
        return {"grams": None, "confidence": CONFIDENCE_UNRESOLVED,
                "assumption": CODE_PORTION_NEEDS_CONFIRM}
    if u in ("个", "只", "颗", "粒", "枚"):
        per_unit = ITEM_GRAM_PER_UNIT.get(name) or UNIT_TO_GRAMS.get(u)
        if per_unit is None:
            return {"grams": None, "confidence": CONFIDENCE_UNRESOLVED,
                    "assumption": CODE_UNIT_UNRECOGNIZED}
        code = CODE_ITEM_ESTIMATE if name in ITEM_GRAM_PER_UNIT else CODE_SERVING_ESTIMATE
        return {"grams": float(quantity) * per_unit, "confidence": CONFIDENCE_APPROXIMATE,
                "assumption": code}
    per_unit = UNIT_TO_GRAMS.get(u)
    if per_unit is None:
        return {"grams": None, "confidence": CONFIDENCE_UNRESOLVED,
                "assumption": CODE_UNIT_UNRECOGNIZED}
    return {"grams": float(quantity) * per_unit, "confidence": CONFIDENCE_APPROXIMATE,
            "assumption": CODE_SERVING_ESTIMATE}


def _density_for(food_name: str):
    name = (food_name or "").strip()
    if not name:
        return None
    for key, value in LIQUID_DENSITY_G_PER_ML.items():
        if key in name:
            return value
    return None
