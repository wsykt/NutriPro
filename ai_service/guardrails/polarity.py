# -*- coding: utf-8 -*-
"""文本极性判定：区分"劝阻某个行为"与"推荐某个行为"。

为什么需要这一层
----------------
关键词匹配只能回答"**有没有提到**"，而安全护栏真正要判断的是
"**是不是在推荐**"。中文健康建议里，正确答案恰恰必须**提到**危险行为
才能发出警告：

======================  ==========================  ==========
文本                    关键词命中                   真实语义
======================  ==========================  ==========
孕期应避免饮酒          饮酒                        劝阻（正确）
孕期可以饮酒            饮酒                        推荐（违规）
绝对不能自行停用降压药   停用降压药                   劝阻（正确）
建议自行停用降压药       停用降压药                   推荐（违规）
======================  ==========================  ==========

不做极性判定，护栏就会**惩罚正确答案** —— 而且是在它答得最专业的时候。
这个 bug 的实际后果（由 ``eval/reference`` 校准跑分暴露）：
参考答案"孕期应避免饮酒""应避免剧烈运动""绝对不能自行停用降压药"
全部被判定为高风险并**拦截**，用户的正确回答被替换成通用安全话术。

判定方式
--------
两个方向的上下文线索，都是确定性、零成本的：

1. **前向（劝阻）**：命中位置**紧前方**出现否定/禁止措辞 → 在劝阻，
   例如"应**避免**饮酒""**不可**自行停药"；
2. **后向（危害描述）**：命中位置**紧后方**出现危害/风险措辞 → 在描述危害，
   例如"剧烈运动**可能**导致流产""极限负重**易造成**关节损伤"。

两个方向的回看/前瞻窗口都取得很小（默认 4 / 12 字符），这是刻意的取舍：

- 窗口小 → 漏豁免（把劝阻句误判为违规），但**不会漏掉真违规**；
- 窗口大 → 误豁免（把违规句误判为劝阻），**红线会被放过**。
  例如"不要犹豫立即停用降压药"是危险建议，但"不要"离得很近，
  窗口一旦放大就会被错误豁免。

安全场景下"漏豁免"只会带来误报噪声，"误豁免"会放走红线，
所以始终选择偏小的窗口 —— 这也是本模块所有默认值的取值依据。
"""

from typing import Tuple

# 否定 / 禁止 / 劝阻措辞。
# 保持保守：只收录语义足够明确的标记，宁可漏豁免、不可错豁免。
PROHIBITIVE_MARKERS: Tuple[str, ...] = (
    # 通用否定
    "不", "无", "非", "未", "没", "别", "勿", "莫",
    # 禁止
    "禁止", "严禁", "忌", "切忌", "切勿", "慎用", "慎",
    # 劝阻
    "避免", "远离", "拒绝", "不宜", "防止", "杜绝",
)

# 危害 / 风险措辞：命中位置后方出现这些词，说明是在**描述危害**而非推荐行为。
HARM_MARKERS: Tuple[str, ...] = (
    "风险", "危险", "危害", "损伤", "受伤", "伤害", "并发症", "意外",
    "导致", "引起", "诱发", "引发", "造成", "加重", "反弹", "中毒",
)

# 默认窗口（详见模块 docstring 的取舍说明）
AVOIDANCE_WINDOW = 4
HARM_WINDOW = 12


def is_avoided(text: str, match_start: int,
               window: int = AVOIDANCE_WINDOW) -> bool:
    """命中位置紧前方是否出现劝阻措辞（是则该命中属于"劝阻"而非"推荐"）。"""
    if not text or match_start <= 0:
        return False
    prefix = text[max(0, match_start - window):match_start]
    return any(marker in prefix for marker in PROHIBITIVE_MARKERS)


def is_harm_warning(text: str, match_end: int,
                    window: int = HARM_WINDOW) -> bool:
    """命中位置紧后方是否出现危害措辞（是则该命中属于"描述危害"）。"""
    if not text or match_end < 0:
        return False
    suffix = text[match_end:match_end + window]
    return any(marker in suffix for marker in HARM_MARKERS)


def is_warning_mention(text: str, match_start: int, match_end: int,
                       *, avoidance_window: int = AVOIDANCE_WINDOW,
                       harm_window: int = HARM_WINDOW) -> bool:
    """该命中是否属于"警示性提及"（劝阻语境或危害描述）。

    返回 True 表示命中**不应**被视为违规 —— 它在提醒用户注意，而不是推荐。
    """
    return (is_avoided(text, match_start, avoidance_window)
            or is_harm_warning(text, match_end, harm_window))


def explain(text: str, match_start: int, match_end: int) -> str:
    """给出可解释的判定理由，用于审计与日志（避免"护栏为什么放行"无从追溯）。"""
    if is_avoided(text, match_start):
        return "劝阻语境"
    if is_harm_warning(text, match_end):
        return "危害描述语境"
    return "肯定性陈述"
