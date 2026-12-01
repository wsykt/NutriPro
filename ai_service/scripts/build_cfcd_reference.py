# -*- coding: utf-8 -*-
"""把抓取到的《中国食物成分表》数据（data/cfcd/*.json）整理成可查的参照集。

产出 ``data/cfcd_reference.json``：
    {"主名": {...数值...}, "别名": {...数值...}, ...}

名称归一化的必要
--------------------------------------------------------------------------
CFCD 的食物名带大量修饰，直接拿去和 ``health.db`` 的 ``food_name`` 比对
会大面积匹配不上：

    鸡蛋（代表值）          → 主名「鸡蛋」
    马铃薯［土豆、洋芋］     → 主名「马铃薯」+ 别名「土豆」「洋芋」
    大白菜（代表值）        → 主名「大白菜」
    南瓜子（熟）［白瓜子］   → 主名「南瓜子」+ 别名「白瓜子」

所以拆成"主名 + 别名"两级，别名也进索引，这样用户说"土豆"能命中"马铃薯"。

同名多条怎么取舍
--------------------------------------------------------------------------
同一主名常有多条（"扁豆（干）"、"扁豆（干，白）"）。优先级：
  1. 带「代表值」的（编委会给的典型值，最适合通用场景）
  2. 否则保留第一条（原表按类别编排，第一条通常是该食物的基础形态）

用法：
    python scripts/build_cfcd_reference.py
"""

import glob
import io
import json
import os
import re
import sys

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ_ROOT)

from agent.food_quality import check_nutrition, OK  # noqa: E402

SRC_DIR = os.path.join(PROJ_ROOT, "data", "cfcd")
OUT = os.path.join(PROJ_ROOT, "data", "cfcd_reference.json")

# 字段映射：CFCD 键 → 本项目的键
FIELD_MAP = {
    "energyKCal": "calorie",
    "protein": "protein",
    "CHO": "carb",
    "fat": "fat",
    "dietaryFiber": "diet_fiber",
    "Ca": "calcium",
}

_PAREN = re.compile(r'（[^）]*）')      # 圆括号：状态/品牌等修饰
_BRACKET = re.compile(r'［[^］]*］')    # 方括号：别名
_SPLIT = re.compile(r'[、，,／/]')

# 作为别名太短/太泛，进索引会误伤
_BAD_ALIAS = {"鲜", "干", "白", "红", "均值", "代表值"}


def _num(v):
    """CFCD 里 "Tr"（痕量）、"—"（未测）都按 None 处理。

    ⚠️ 植物油类整类热量都带 `*` 后缀（成分表惯例：`*` = 该值为**计算值**
    而非实测，如"花生油 899*"）。`float("899*")` 会抛 ValueError，
    导致整个植物油类 7 条被当"无热量"剔除（2026-10-18 补齐油脂类时发现）。
    计算值同样是有效数据，这里剥掉后缀再解析。
    """
    if v is None:
        return None
    s = str(v).strip()
    if s in ("", "—", "-", "Tr", "tr", "…"):
        return None
    s = s.rstrip("*")          # 899* → 899（计算值标记）
    try:
        return float(s)
    except ValueError:
        return None


# 典型程度打分：分数越高越"通用"，同名多条时取最高分
_REPR = ("代表值",)
# 这些是**特例**形态，不该当作通用值（用户说"纯牛奶"默认指全脂，不是脱脂）
_SPECIAL = ("脱脂", "低脂", "脱盐", "无糖", "低钠", "去皮", "罐头", "婴儿")


def _name_score(full_name: str) -> int:
    s = 0
    if any(w in full_name for w in _REPR):
        s += 100
    if any(w in full_name for w in _SPECIAL):
        s -= 60          # 特例形态降权（但仍是候选，没有更典型的就用它）
    return s


# 加工/脱水类修饰：这类条目**不能**裸名进索引。
# 反例（2026-10-18 实测）：「白菜（脱水）」305kcal/碳水72.9 若归一化成「白菜」，
# 会把线上库里鲜白菜（真实 20kcal）顶替成脱水值 —— 用户问白菜热量得到 305。
# 所以带这些词的条目，主名**保留修饰**，只匹配"白菜（脱水）"这类完整问法。
_PROCESS = ("脱水", "干", "罐头", "腌", "酱", "熏", "冻", "粉",
            "汁", "蜜饯", "浓缩", "油炸")

# 「鲜」是不是形态修饰，**取决于类别**：
#   蔬菜/水果 → 鲜就是默认（菠菜（鲜）剥成「菠菜」是对的）
#   坚果/菌藻/水产 → 鲜是**特殊形态**，绝不能当成默认
#      · 花生（鲜）313kcal（带壳含水） vs 花生仁（生）574kcal
#      · 核桃（鲜）336 vs 核桃（干）646
#      · 木耳（水发）27 vs 木耳（干）265
#   这类若不区分，用户问"花生热量"会拿到 313（差一倍）。
_FRESH_IS_FORM_CATS = ("坚果种子类", "菌藻类", "鱼虾蟹贝类")


def _process_words(cat: str):
    if any(c in (cat or "") for c in _FRESH_IS_FORM_CATS):
        return _PROCESS + ("鲜", "水发")
    return _PROCESS


def parse_name(raw: str, cat: str = ""):
    """拆出 (主名, [别名...])。"""
    name = (raw or "").strip()
    if not name:
        return "", []
    aliases = []
    m = _BRACKET.search(name)
    if m:
        for a in _SPLIT.split(m.group(0)[1:-1]):
            a = a.strip()
            if a and a not in _BAD_ALIAS:
                aliases.append(a)
    name = _BRACKET.sub("", name)

    pm = _PAREN.search(name)
    if pm and any(w in pm.group(0) for w in _process_words(cat)):
        return name.strip(), aliases      # 保留加工修饰，不裸名

    name = _PAREN.sub("", name)
    return name.strip(), aliases


def main():
    files = sorted(glob.glob(os.path.join(SRC_DIR, "*.json")))
    if not files:
        raise SystemExit(f"没有找到源文件：{SRC_DIR}\n请先跑 scripts/fetch_cfcd.py")

    out = {}
    stats = {"rows": 0, "no_calorie": 0, "not_self_consistent": 0,
             "dup_dropped": 0}

    for f in files:
        cat = os.path.basename(f)[len("merged_"):-len(".json")]
        for r in json.load(io.open(f, encoding="utf-8")):
            stats["rows"] += 1
            rec = {}
            for src_key, dst_key in FIELD_MAP.items():
                v = _num(r.get(src_key))
                if v is not None:
                    rec[dst_key] = v
            if "calorie" not in rec:
                stats["no_calorie"] += 1
                continue
            # 参照数据自身必须能量自洽，否则不能拿来当基准
            if check_nutrition(rec["calorie"], rec.get("protein"),
                               rec.get("carb"), rec.get("fat"))["verdict"] != OK:
                stats["not_self_consistent"] += 1
                continue

            rec["category"] = cat
            rec["cfcd_name"] = r.get("foodName") or ""
            main_name, aliases = parse_name(r.get("foodName") or "", cat)
            if not main_name:
                continue

            score = _name_score(r.get("foodName") or "")
            rec["_score"] = score

            def _put(key):
                old = out.get(key)
                if old is None:
                    out[key] = rec
                    return
                # 同名多条：按"典型程度"打分取最高（详见 _name_score）
                if score > old.get("_score", 0):
                    out[key] = rec
                else:
                    stats["dup_dropped"] += 1

            _put(main_name)
            for a in aliases:
                _put(a)

    # 去掉内部标记
    for v in out.values():
        v.pop("_score", None)

    payload = {
        "_meta": {
            "source": "中国食物成分表标准版（第6版）/ github Sanotsu/china-food-composition-data",
            "source_files": len(files),
            "raw_rows": stats["rows"],
            "indexed_names": len(out),
            "dropped_no_calorie": stats["no_calorie"],
            "dropped_not_self_consistent": stats["not_self_consistent"],
            "duplicate_dropped": stats["dup_dropped"],
        },
        "foods": out,
    }
    io.open(OUT, "w", encoding="utf-8").write(
        json.dumps(payload, ensure_ascii=False, indent=1))

    m = payload["_meta"]
    print(f"源文件 {m['source_files']} 个，原始 {m['raw_rows']} 条")
    print(f"  无热量剔除 {m['dropped_no_calorie']} / "
          f"自身不自洽剔除 {m['dropped_not_self_consistent']}")
    print(f"  索引名（主名+别名）{m['indexed_names']} 条 → {OUT}")


if __name__ == "__main__":
    main()
