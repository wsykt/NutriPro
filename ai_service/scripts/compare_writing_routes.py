# -*- coding: utf-8 -*-
"""对照实验：2 个主题 × 4 种写作路线（docs/129）。

四条路线
-------
A 现有      ：项目的 SYSTEM_STAGE1 原样
B 去AI味    ：A + humanizer 规则（通用 10 条 + 科普特有 5 条）
C STORM式   ：先建「论断—证据表」→ 再写正文（参考 STORM 的研究先行）
D 结合      ：C 的结构 + B 的语域

为什么四条路线用**同一份素材**
---------------------------
对照的是「写作方法」，不是「检索到什么」。素材一致，差异才归因于方法。
素材取自项目现有母稿里的事实段（维生素D 那篇）+ 同构的膳食纤维素材。

产物：docs/129-四路线对照样本-2026-11-01.md
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

AI_DIR = Path(__file__).resolve().parent.parent
ROOT = AI_DIR.parent
OUT_MD = ROOT / "docs" / "129-四路线对照样本-2026-11-01.md"

# ---------------- 素材（四条路线共用，不随版本变） ----------------

MATERIAL_VITD = """【知识库素材 · 维生素D】
1. 维生素D参与钙吸收与骨骼肌肉功能，主要膳食来源为富脂鱼类、蛋黄、强化食品。
2. 中国居民膳食营养素参考摄入量：成人维生素D推荐摄入量 10 μg/d（400 IU），65岁以上 15 μg/d（600 IU）。
3. 2024年内分泌学会指南：不建议一般健康且未满75岁成人在现行膳食参考摄入量之外为预防疾病常规追加维生素D，也不建议该人群常规检测25(OH)D。
4. USPSTF 2021：对无症状成人筛查维生素D缺乏给出"I"声明（证据不足）。
5. VITAL骨折附属试验：中老年成人补充维生素D3 vs 安慰剂，未发现总体、非椎体或髋部骨折风险显著下降；但参与者并非按维生素D缺乏、低骨量或骨质疏松筛选。
6. 日照合成受纬度、季节、防晒、肤色影响；不主张以暴晒替代评估。
7. 已确诊缺乏、骨软化、骨质疏松患者需个体化治疗，不适用上述一般人群结论。
"""

MATERIAL_FIBER = """【知识库素材 · 膳食纤维】
1. 膳食纤维分为可溶性与不可溶性。可溶性纤维（β-葡聚糖、果胶）在肠道形成凝胶，延缓胃排空与葡萄糖吸收；不可溶性纤维（纤维素、木质素）主要增加粪便体积、缩短肠道通过时间。
2. 中国居民膳食指南建议成人每日摄入膳食纤维 25–30 g；实际调查显示城市居民平均摄入约 11 g。
3. 全谷物、豆类、蔬菜、水果是主要来源。精制米面在加工中损失大部分纤维。
4. 突然大幅增加纤维摄入可能引起腹胀、排气增多；建议逐步增加并同时增加饮水。
5. 可溶性纤维对血脂有一定改善作用（LDL-C 降低幅度个体差异大）；对血糖的作用与纤维类型、食物基质、进食顺序有关。
6. 肠易激综合征（IBS）患者对某些可发酵纤维（FODMAPs）敏感，需个体化调整；炎症性肠病活动期需遵医嘱。
7. 纤维补充剂不能替代天然食物中的其他营养素；不主张以补充剂作为主要来源。
"""

# ---------------- 四条路线的 system prompt ----------------

BASE = """你是营养学科普文章写作专家。仅基于给定素材写作，不引入素材外的事实，不编造文献编号。
输出使用 Markdown，包含三级小标题，正文 1200–1600 字。"""

A_SYSTEM = BASE + """
按以下结构写：先概述，再分点讲清机制、摄入建议、常见误区，最后给行动建议。
每个小节都要有实质内容，不要只写提纲。"""

B_SYSTEM = BASE + """
在写作时严格遵守以下语域与文风要求（这是本项目专用的科普语域，不是学术论文）：

【语域】
- 称自己用"这篇"或"我们"，不用"本文""本研究"
- 不用上标引用 [1][3]；要提来源就在正文里说"2024 年内分泌学会的指南"
- 小标题用问题或结论，不用"（一）（二）"这类序号
- 加粗只标结论句，一段最多一处，不标术语

【禁止的中文 AI 味】
1. 不要"首先/其次/再次/最后"编号
2. 不要三元并列（既要…又要…还要…）
3. 段末不要"由此可见""综上所述""具有重要意义"
4. 不要模糊归因（"有研究表明""专家指出"——要么说清是谁，要么不说）
5. 不要填充短语（"在一定程度上""从某种意义上说"）
6. 不要 AI 高频词（"值得注意的是""不难发现""综上所述"）
7. 不要回避"是"（别写"起到了…的作用"）
8. 不要四字短语堆砌的对仗
9. 一段里破折号不超过一个
10. 不要重复：同一件事只说一次

【健康科普特有】
11. 不要在结尾堆免责话术；边界写进正文该说的位置
12. 删掉空泛套话（"既不能…也不能…要科学合理"这种），**但保留有证据意义的不确定性**
13. 数字给准的并注明来源；不要"大约""大致""通常"叠加
14. 不把"相关"写成"因此该补"——相关≠因果≠建议
15. 每给一条具体建议，都要能回答"谁不适用"
16. **不得为了鲜明态度扩大结论**：改写后的句子必须能还原回素材里的
    「人群 / 目的 / 结局 / 证据局限」。还原不了、或比原文更绝对，就是改错了。
    特别是：证据不足（I 声明）≠ 证明无效；不建议常规做 ≠ 做了没用。

【判断标准】念出来像跟人说话就对了，像答辩就过了。"""

C_SYSTEM = BASE + """
按「研究先行」的方式写，分两步思考（第二步的输出才是正文）：

第一步（内部完成，不输出）：建一张「论断—证据表」。
每一行是：我要下的论断 | 素材里的哪条支持它 | 这条证据的适用人群 | 有没有反证或边界。
如果某个论断找不到素材支持，就不要写它。

第二步：基于这张表写正文。要求：
- 先写"读者最可能搞错的点"，再展开
- 每个论断后面能追溯到素材编号
- 明确写出"这条不适用于谁"
- 不要为了结构整齐而凑小节；素材支持几层就写几层"""

D_SYSTEM = C_SYSTEM + """

另外，语言上遵守以下要求：
- 称自己用"这篇"或"我们"；不用"本文"
- 不用上标引用；来源在正文里说清是谁
- 小标题用问题或结论
- 不要"首先/其次"、三元并列、段末总结句、模糊归因、填充短语、AI 高频词
- 数字给准的并注明来源
- 不把"相关"写成"因此该补"
- 每给一条建议都能回答"谁不适用"
- **不得为了鲜明态度扩大结论**：改写后必须能还原回素材的人群/目的/结局/证据局限
- 证据不足（I 声明）≠ 证明无效；不建议常规做 ≠ 做了没用
- 念出来像跟人说话，不像答辩"""

VARIANTS = [
    ("A 现有路线", A_SYSTEM),
    ("B 去AI味", B_SYSTEM),
    ("C STORM式研究先行", C_SYSTEM),
    ("D 研究先行+去AI味", D_SYSTEM),
]

TOPICS = [
    ("维生素D要不要补", MATERIAL_VITD),
    ("膳食纤维吃够了吗", MATERIAL_FIBER),
]


def load_key() -> tuple[str, str]:
    env = AI_DIR / ".env"
    key = base = ""
    for line in env.read_text(encoding="utf-8").splitlines():
        if line.startswith("DEEPSEEK_API_KEY="):
            key = line.split("=", 1)[1].strip()
        if line.startswith("DEEPSEEK_BASE_URL="):
            base = line.split("=", 1)[1].strip()
    return key, (base or "https://api.deepseek.com")


def call_llm(key: str, base: str, system: str, user: str, timeout: int = 300) -> str:
    payload = {
        "model": "deepseek-chat",
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0.7,
        "max_tokens": 4000,
    }
    req = urllib.request.Request(
        f"{base.rstrip('/')}/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {key}"},
        method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = json.loads(r.read())
    return body["choices"][0]["message"]["content"]


def count_ai_tells(text: str) -> dict:
    """粗统计：只做客观计数，不做判断。"""
    pats = {
        "本文/本研究": r"本文|本研究",
        "首先/其次/再次": r"首先|其次|再次",
        "综上所述/由此可见": r"综上所述|由此可见|具有重要意义",
        "值得注意的是": r"值得注意的是|不难发现",
        "在一定程度上": r"在一定程度上|从某种意义上",
        "大约/大致/通常": r"大约|大致|通常",
        "上标引用[n]": r"\[\d{1,2}\]",
        "破折号——": r"——",
        "加粗**": r"\*\*",
    }
    return {k: len(re.findall(v, text)) for k, v in pats.items()}


def main() -> int:
    key, base = load_key()
    if not key:
        print("没有 DEEPSEEK_API_KEY")
        return 2

    results = []
    for topic, material in TOPICS:
        for name, system in VARIANTS:
            user = f"主题：{topic}\n\n{material}\n\n请按你的写作要求，围绕这个主题写一篇科普文章。"
            t0 = time.time()
            try:
                text = call_llm(key, base, system, user)
                elapsed = round(time.time() - t0, 1)
                results.append({"topic": topic, "variant": name, "text": text,
                                "elapsed": elapsed, "ok": True})
                print(f"[OK] {topic} / {name}  {len(text)} 字  {elapsed}s")
            except Exception as e:
                results.append({"topic": topic, "variant": name, "text": "",
                                "elapsed": round(time.time() - t0, 1),
                                "ok": False, "err": f"{type(e).__name__}: {e}"})
                print(f"[FAIL] {topic} / {name}  {e}")

    # ---- 生成对照文档 ----
    lines = ["# 四路线对照样本（维生素D / 膳食纤维）", "",
             "日期：2026-11-01",
             "用途：**人工对照分析**，不是质量评分。四条路线用同一份素材，差异归因于写作方法。",
             "", "## 路线说明", "",
             "| 版本 | 做法 |", "|---|---|",
             "| A 现有 | 项目 `SYSTEM_STAGE1` 原样：概述 → 机制 → 建议 → 误区 → 行动 |",
             "| B 去AI味 | A + humanizer 规则（通用 10 条 + 科普特有 5 条） |",
             "| C STORM式 | 先建「论断—证据表」（内部）再写正文，强制追溯素材、写适用边界 |",
             "| D 结合 | C 的结构 + B 的语域 |", "",
             "## 客观计数（不是质量评分，只供对照时参考）", ""]

    metrics = []
    for r in results:
        if not r["ok"]:
            continue
        c = count_ai_tells(r["text"])
        metrics.append((r["topic"], r["variant"], len(r["text"]), c))

    if metrics:
        keys = list(metrics[0][3].keys())
        lines.append("| 主题 | 版本 | 字数 | " + " | ".join(keys) + " |")
        lines.append("|---|---|---|" + "---|" * len(keys))
        for topic, variant, n, c in metrics:
            lines.append(f"| {topic} | {variant} | {n} | "
                         + " | ".join(str(c[k]) for k in keys) + " |")
        lines.append("")
        lines.append("> 「加粗**」「破折号——」本身不是 AI 味，但过量是信号。"
                     "「本文/首先/综上所述」在科普里基本可以视为该删。")
        lines.append("")

    for topic, _m in TOPICS:
        lines.append(f"---\n\n# 主题：{topic}\n")
        for r in results:
            if r["topic"] != topic:
                continue
            lines.append(f"## {r['variant']}\n")
            if not r["ok"]:
                lines.append(f"> 生成失败：{r.get('err')}\n")
                continue
            lines.append(f"*{len(r['text'])} 字，{r['elapsed']}s*\n")
            lines.append(r["text"].strip() + "\n")

    OUT_MD.write_text("\n".join(lines), encoding="utf-8")
    ok = sum(1 for r in results if r["ok"])
    print(f"\n{ok}/{len(results)} 篇成功 → {OUT_MD}")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
