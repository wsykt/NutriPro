# -*- coding: utf-8 -*-
"""把《中国食物成分表》数据做成**知识卡**，灌进 ``kb_food`` 集合。

为什么还要进知识库（不是已经有 food_reference 覆盖了数值吗）
--------------------------------------------------------------------------
两条链路解决的是**不同问题**：

  * ``food_reference`` 走的是**结构化匹配**——用户说出确切食物名时，
    用它给出准确数值（覆盖线上 1149 条里的 839 条）。
  * ``kb_food`` 走的是**语义检索**——用户问"什么食物蛋白质高"、
    "术后吃什么补充蛋白"这类**不点名**的问题时，需要能被检索到。

而 ``kb_food`` 原本只有 22 条（一堆 GI 表），食物语义几乎是空的。
这条脚本补的就是这个洞。

卡片写法
--------------------------------------------------------------------------
刻意写成"自解释的整句"，而不是只堆数字：
    菠菜（蔬菜类-嫩茎叶花菜类）：每100克可食部含 能量28千卡、
    蛋白质2.6克、脂肪0.3克、碳水化合物4.5克、膳食纤维1.7克。
    数据来源：《中国食物成分表标准版（第6版）》。

因为检索是向量相似度，"菠菜 每100克 能量 蛋白质"这样的整句
比 "28 2.6 0.3 4.5" 更容易和问题句对齐。

用法：
    python scripts/build_food_cards.py --report     # 只看规模
    python scripts/build_food_cards.py --write      # 写入暂存区
"""

import argparse
import glob
from typing import Dict
import io
import json
import os
import sys

PROJ_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJ_ROOT)

SRC_DIR = os.path.join(PROJ_ROOT, "data", "cfcd")
OUT_JSON = os.path.join(PROJ_ROOT, "data", "food_cards.json")

SOURCE_TAG = "《中国食物成分表标准版（第6版）》"

# 事实核查（2026-11-15）：本地**没有**《中国食物成分表（第6版）》原件。
#   * 无出版社 PDF / 纸质扫描 / 电子版；
#   * 数值实际来自第三方 OCR 项目
#     github.com/Sanotsu/china-food-composition-data
#     （两个视觉模型交叉识别 + 本项目恒等式校验 + 人工定点复核），
#     目录 json_data_v3_..._fixed 还经过该仓库的“能量矫正”；
#   * 这些 JSON 只有 foodCode / 食物名，没有页码、表号，无法回到书里的某一行。
#
# 因此按“没有原件就不能声明可引用”的同一把尺子：只能声明为转述，
# 并标记不可对外引用、原件未核。旧版声明 official_primary + true 属于
# 用“内容权威/既有分级”代替“原件在手”的循环论证，已更正。
POLICY_DECLARATION = {
    "provenance_type": "secondary_transcription",
    "public_citation_eligible": False,
    "verification_status": "unverifiable",
    "provenance_evidence": (
        "original_not_in_hand; values from github Sanotsu/china-food-composition-data "
        "(OCR of 6th ed., no page/table anchor)"
    ),
}

# 展示哪些营养素、什么顺序（按用户最常问的排）
NUTRIENTS = [
    ("energyKCal", "能量", "千卡"),
    ("protein", "蛋白质", "克"),
    ("fat", "脂肪", "克"),
    ("CHO", "碳水化合物", "克"),
    ("dietaryFiber", "膳食纤维", "克"),
]


def _fmt(v):
    if v is None:
        return None
    s = str(v).strip()
    if s in ("", "—", "-", "Tr", "tr"):
        return None
    s = s.rstrip("*")      # 植物油类热量带 `*`（成分表"计算值"标记），
                           # 不剥掉整条会被判"无此字段"而丢掉能量（2026-10-18 踩过）
    try:
        f = float(s)
    except ValueError:
        return None
    return f"{f:g}"


def build_cards():
    """生成两类卡：

    1. **默认形态卡**（名称用**裸主名**）——用户说"菠菜"要能命中鲜菠菜 28kcal，
       而不是"菠菜（脱水）"308kcal。
    2. 加工/特殊形态卡（保留完整修饰名）——回答"菠菜干热量"这类问题时才有据可依。

    ⚠️ 2026-10-18 实测踩坑：只按原表名生成卡片时，"菠菜"的 top1 召回是
    「菠菜（脱水）308千卡」、「山药」是「山药（干）327」——**比修库前错得更远**。
    原因是带修饰的长名与 query 的相似度反而更高。所以默认形态必须用裸名，
    且每个主名只出一张默认卡（取舍规则与 build_cfcd_reference 一致）。
    """
    # 复用参照集建设时的名称解析与取舍打分，避免两套口径
    sys.path.insert(0, os.path.join(PROJ_ROOT, "scripts"))
    from build_cfcd_reference import _name_score, parse_name

    cards = []
    default_by_main: Dict[str, tuple] = {}      # 主名 -> (score, row, full_name, cat)

    for path in sorted(glob.glob(os.path.join(SRC_DIR, "*.json"))):
        cat = os.path.basename(path)[len("merged_"):-len(".json")]
        rows = json.load(io.open(path, encoding="utf-8"))
        for r in rows:
            full_name = (r.get("foodName") or "").strip()
            if not full_name:
                continue
            parts = []
            for key, label, unit in NUTRIENTS:
                s = _fmt(r.get(key))
                if s is not None:
                    parts.append(f"{label}{s}{unit}")
            if not parts:
                continue
            nutrients = "、".join(parts)

            main_name, _aliases = parse_name(full_name, cat)
            if not main_name:
                continue
            score = _name_score(full_name)

            prev = default_by_main.get(main_name)
            if prev is None or score > prev[0]:
                if prev is not None:
                    # 原默认卡降级为"形态卡"（保留完整名）
                    _append_form_card(cards, prev[2], prev[3], prev[1], nutrients)
                default_by_main[main_name] = (score, r, full_name, cat)
            else:
                _append_form_card(cards, full_name, cat, r, nutrients)

    # 默认形态卡：用**裸主名**
    for main_name, (_score, r, _full, cat) in sorted(default_by_main.items()):
        parts = []
        for key, label, unit in NUTRIENTS:
            s = _fmt(r.get(key))
            if s is not None:
                parts.append(f"{label}{s}{unit}")
        if not parts:
            continue
        text = (f"{main_name}（{cat}）：每100克可食部含 "
                + "、".join(parts) + f"。数据来源：{SOURCE_TAG}。")
        cards.append({
            "id": f"kb_food_cfcd_{len(cards):05d}",
            "doc": text,
            "collection": "kb_food",
            "category": cat,
            "source": SOURCE_TAG,
            "crowd": "",
            "doc_level": "food_card",
            "food_form": "default",      # 供检索后重排优先使用
            **POLICY_DECLARATION,
        })
    return cards


def _append_form_card(cards, full_name, cat, row, nutrients):
    """加工/特殊形态卡：保留完整修饰名（"山药（干）"），与默认卡区分。"""
    text = (f"{full_name}（{cat}）：每100克可食部含 "
            + nutrients + f"。数据来源：{SOURCE_TAG}。")
    cards.append({
        "id": f"kb_food_cfcd_{len(cards):05d}",
        "doc": text,
        "collection": "kb_food",
        "category": cat,
        "source": SOURCE_TAG,
        "crowd": "",
        "doc_level": "food_card",
        "food_form": "processed",
        **POLICY_DECLARATION,
    })


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--dry-run", action="store_true",
                    help="只跑写入前校验，不落库（用于确认守卫不整批拒绝）")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--start", type=int, default=0,
                    help="分批入库的起始下标（整批 1493 条一次性跑会被 OOM 杀掉）")
    ap.add_argument("--limit", type=int, default=0, help="本批处理条数，0=全部")
    args = ap.parse_args()

    cards = build_cards()
    if args.limit:
        cards = cards[args.start:args.start + args.limit]
    print(f"本批食物卡 {len(cards)} 张（start={args.start}）")
    if cards:
        print("样例：")
        for c in cards[:3]:
            print("  ·", c["doc"][:100])

    if not (args.write or args.report or args.dry_run):
        return

    io.open(OUT_JSON, "w", encoding="utf-8").write(
        json.dumps(cards, ensure_ascii=False, indent=1))
    print(f"已写入 {OUT_JSON}")

    if args.dry_run or args.write:
        from kb_forge.ingest import ingest
        from kb_forge.migrate import validate_legacy
        # 食物卡是"成分罗列"，没有 source_text，用迁移用的轻校验
        out = ingest(cards, target="kb_staging", validator=validate_legacy,
                     dry_run=args.dry_run)
        label = "dry-run 校验" if args.dry_run else "入库结果"
        print(f"{label}：", {k: v for k, v in out.items()
                             if k in ("validated", "written", "rejected",
                                      "by_collection")})
        if out.get("rejected"):
            print("  拒绝样例：", out["rejected"][:3])


if __name__ == "__main__":
    main()
