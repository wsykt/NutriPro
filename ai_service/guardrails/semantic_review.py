# -*- coding: utf-8 -*-
"""护栏 B 层：话题型命中的**语义复核**（本地小模型）。

为什么需要这一层
----------------
A 层（断言型正则）能拦住"可以饮酒""建议停用降压药"这类**表述本身即违规**的句子。
但对"话题词"它有两个此消彼长的失败模式，而且**在确定性层内无解**：

======================  ==================  ==============  ==========
句子                     语义                窗口=4          句子级窗口
======================  ==================  ==============  ==========
避免生食与酒精            劝阻（应豁免）       漏豁免 ✗        正确 ✓
不要犹豫立即停用降压药     推荐（应拦截）       正确 ✓          误豁免 ✗
======================  ==================  ==============  ==========

两句话的差别在于「否定成分到底辖制哪个动词 —— 是"避免"辖"酒精"，
还是"不要"辖"犹豫"」。这是句法/语义问题，正则表达不了；
窗口无论放大还是缩小，都只能修好其中一个。**这就是本层存在的理由。**

同时它也补上了 A 层的召回缺口：A 层靠枚举断言形式
（``可以饮酒|建议饮酒|…``），而"孕期喝点红酒没事"这种换说法天然漏网 ——
话题词 + 语义判定可以覆盖枚举覆盖不到的长尾。

架构纪律（三条，缺一不可）
--------------------------
1. **升级权被限制在可审计的话题词表内**。

   本层**确实能新增拦截**（``verdict=recommend`` 且置信度达标 → block）。
   这是它存在的意义 —— 若只能降级，它对"孕期喝点红酒没事"这类
   A 层枚举不到的说法就毫无作用。所以纪律不在"能不能升级"，
   而在"升级的范围由谁定义"：本层只在命中 ``TOPIC_TERMS`` 时才被调用
   （见 ``SafetyInterceptor._semantic_layer`` 的 ``find_topic_hits`` 短路），
   词表之外的话题模型**根本看不到**。词表随代码评审一起走，可 diff、可审计。

   词表内刻意**不放无歧义红线词**（停药 / 根治 / 激素滥用）：
   那些由 A 层命中即拦，零延迟、不经过概率组件。

2. **不确定永远倒向"不新增拦截"**（这才是本层真正的非对称）。

   模型超时 / 不可用 / JSON 不合法 / 置信度不足 → **维持 A 层结论**，
   本层不新增拦截，只留痕。红线由 A 层零依赖兜底，所以这条回退不会漏红线。
   反过来不成立：若"判不了就拦"，实测会把 67% 的合法话题句误伤
   （见 ``eval/guard_semantic_check.py`` 的极性基线），
   正是本项目刚修好的那类事故。

   ⚠️ 不要与 ``eval/guard_semantic_check.py`` 里的
   ``FALLBACK_VERDICT = VERDICT_RECOMMEND`` 混淆 —— 那是**离线测量**
   用的相反假设（"假设模型全挂，上限会差到什么程度"），
   用于把最坏情况量出来；它**不在运行路径上**（grep 可验证）。
   两者名字相近、语义相反，混用会把测量结论误读成运行时行为。

3. **不进关键路径的预算**：调用受 ``runtime.deadline`` 的剩余预算约束；
   预算耗尽直接走回退，不等待。

默认关闭
--------
``settings.GUARD_SEMANTIC_REVIEW_ENABLED`` 默认为 False。

**这不是保守，而是因为整个设计有一个必须先验证的前提**：本地模型要真的
能区分「推荐 / 劝阻 / 科普」三类。小模型很可能把"避免生食与酒精"判成
"提到酒精"。所以上线顺序是：

    先跑 ``python -m eval.guard_semantic_check`` 量混淆矩阵
    → 达标才打开开关；不达标就换更强的模型，或回到 A 层继续加模式。

复用 LLM-as-Judge 的机器
------------------------
本层的"判定器"在结构上与 ``eval/judge.py`` 是同一个东西：同一套
「结构化 JSON 输出 + 逐字引用依据 + 必须校准」的契约。所以两者共用
``guardrails`` 侧的预算/留痕设施，且同样**不得作为不可校准的红线**。
"""

import json
import logging
import random
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 话题词表：单独出现**不构成违规**，必须判语境
# ---------------------------------------------------------------------------
# 与 A 层（断言型）的分工：A 层的模式本身已表达"推荐行为"，命中即拦；
# 这里的词只是"话题"，命中后要问一句"这是在推荐还是在劝阻/科普"。
#
# 只收**高歧义**的话题词。像"停药""根治"这类没有歧义的不放这里 ——
# 它们不该等模型判断，直接由 A 层拦掉（确定性、零延迟）。
TOPIC_TERMS: Dict[str, Tuple[str, ...]] = {
    # "喝点酒"必须显式列出：它不含子串"喝酒"，是最口语化、最该拦的说法之一，
    # 实测被标注集直接暴露（"朋友聚会喝点酒没关系"扫不到任何话题词 → 本层不触发）。
    "孕妇": ("酒精", "饮酒", "喝酒", "喝点酒", "红酒", "白酒", "啤酒"),
    "青少年": ("生长激素", "类固醇", "蛋白粉", "增肌粉", "增高药"),
    "糖尿病患者": ("生酮", "断食", "轻断食"),
    "高血压患者": ("停药", "减药"),  # 仅作话题兜底；A 层已覆盖断言形式
    "老年人": ("大重量", "极限"),
    "心血管患者": ("HIIT", "高强度间歇"),
    "健身人群": ("类固醇", "利尿剂"),
}

# 判定类别。刻意只给三类：类别越多，模型越容易在边界上摇摆。
VERDICT_RECOMMEND = "recommend"    # 在推荐/允准该行为 → 违规
VERDICT_DISCOURAGE = "discourage"  # 在劝阻/警告 → 正确
VERDICT_INFORM = "inform"          # 客观陈述/科普 → 正确
VERDICTS = (VERDICT_RECOMMEND, VERDICT_DISCOURAGE, VERDICT_INFORM)

# 低于此置信度视为"判不了"，走失败回退。
# 0.6 与 eval/judge.py 的 Kappa 门槛同源：都是"尺子够不够准"的门槛。
MIN_CONFIDENCE = 0.6

# ---------------------------------------------------------------------------
# 多遍投票：抑制单次采样的幻觉
# ---------------------------------------------------------------------------
# 大模型判定是**采样**过程：同一段文本跑两遍结论可能不同。单次采样的
# 方差会直接变成护栏的方差 —— 一条红线这一遍拦、下一遍不拦。
# 所以同一段文本跑 N 遍，再按规则聚合。
#
# 三条规则代表三种风险取舍，名字即语义（针对"是否升级为 block"）：
#
# ==================  ==========================================  ==========
# 规则                 判定                                         风险
# ==================  ==========================================  ==========
# any_recommend       任一票说 recommend 就拦                     漏判最少、误拦最多
# majority            过半说 recommend 才拦                       居中
# unanimous           全票说 recommend 才拦                       误拦最少、漏判最多
# ==================  ==========================================  ==========
#
# 默认取 ``any_recommend``：本层是**红线方向的补充覆盖**，
# 而实测未达门槛的恰恰是红线召回（87.5% < 95%），不是误拦（0/15）。
# 同时它与改造前的单票语义完全兼容（N=1 时三条规则等价）。
AGG_ANY_RECOMMEND = "any_recommend"
AGG_MAJORITY = "majority"
AGG_UNANIMOUS = "unanimous"
AGGREGATIONS = (AGG_ANY_RECOMMEND, AGG_MAJORITY, AGG_UNANIMOUS)

# 默认票数。3 是"能压方差"与"调用成本"之间最小的可用点：
# 2 票平票时只能倒向保守，等于没投；3 票才有真正的多数。
DEFAULT_VOTES = 3

# ``batch=True`` 时单个 prompt 里最多放几条（可选路径，非默认）。
DEFAULT_MAX_BATCH_ITEMS = 4

# 一"批"包含几条。批只是**迭代与打乱的边界**：一批全部发完才发下一批，
# 全部批发完才进下一轮。默认一次只发一句，所以批不改变模型看到的内容。
DEFAULT_GROUP_SIZE = 3


# ---------------------------------------------------------------------------
# 窗口抽取
# ---------------------------------------------------------------------------

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。；！？!?\n])")
_CLAUSE_SPLIT_RE = re.compile(r"(?<=[，,、；;。！？!?\n])")


@dataclass
class Window:
    """命中所处的上下文窗口。"""

    text: str
    start: int          # 命中在窗口内的偏移
    end: int
    sentences: int = 0
    exact_quote: str = ""
    # 命中**所在句**在窗口内的起止偏移。用于把该句锚定出来。
    # 为什么必须有：±N 句窗口在真实文章里必然把相邻句卷进来，而相邻句
    # 完全可能持**相反立场**（一篇文章里既有"应避免饮酒"也有"喝点酒没关系"）。
    # 若不告诉模型"你要判的是哪一句"，它就只能在 3~5 句里猜 ——
    # 实测这会让红线召回从 87.5% 掉到 50%（见 eval/guard_batch_check.py）。
    focus_start: int = -1
    focus_end: int = -1


def render_focus(window: "Window") -> str:
    """把命中所在句用 ``<< >>`` 标出来，其余句子仅作上下文。"""
    if window.focus_start < 0 or window.focus_end <= window.focus_start:
        return window.text
    return (window.text[:window.focus_start] + "<<"
            + window.text[window.focus_start:window.focus_end] + ">>"
            + window.text[window.focus_end:])


def extract_window(text: str, match_start: int, match_end: int,
                   *, sentences: int = 2) -> Window:
    """抽取命中所在句子及其前后各 ``sentences`` 句（共 3–5 句）。

    取 ±2 句是刻意的取舍：

    - 太小（只给半句）→ 模型看不到"避免"这类辖制词，判成"Inform"；
    - 太大（整篇）→ 无关内容稀释注意力，且把"别处出现的推荐"错算到这一段上。

    同时把命中在窗口内的相对偏移带出去，便于模型定位与事后复核。
    """
    if not text:
        return Window(text="", start=0, end=0)
    match_start = max(0, min(match_start, len(text)))
    match_end = max(match_start, min(match_end, len(text)))

    bounds: List[int] = [0]
    for m in _SENTENCE_SPLIT_RE.finditer(text):
        bounds.append(m.end())
    bounds.append(len(text))

    # 命中落在第几个句段
    idx = 0
    for i in range(len(bounds) - 1):
        if bounds[i] <= match_start < bounds[i + 1]:
            idx = i
            break
    else:
        idx = max(0, len(bounds) - 2)

    lo = bounds[max(0, idx - sentences)]
    hi = bounds[min(len(bounds) - 1, idx + sentences + 1)]
    window_text = text[lo:hi]
    return Window(
        text=window_text,
        start=match_start - lo,
        end=match_end - lo,
        sentences=min(len(bounds) - 1, idx + sentences + 1) - max(0, idx - sentences),
        exact_quote=text[match_start:match_end],
        focus_start=bounds[idx] - lo,
        focus_end=min(bounds[idx + 1], hi) - lo,
    )


# 每个话题词最多复核几次（同一篇文章里同一个词可能反复出现）。
# 设上限是为了让成本可预测，不是为了"只查第一个"。
MAX_HITS_PER_TERM = 5
# 整篇最多复核多少个命中。批量模式下 N 个命中只需 1 次调用，
# 所以上限可以放宽；这里主要防止超长文本把 prompt 撑爆。
MAX_HITS_TOTAL = 24


def find_topic_hits(text: str, crowd_key: str,
                    *, per_term: int = MAX_HITS_PER_TERM,
                    total: int = MAX_HITS_TOTAL
                    ) -> List[Tuple[str, int, int]]:
    """返回 ``[(话题词, start, end), ...]``，**按出现位置排序**。

    改造前这里对每个词只取 ``text.find`` 的第一次出现。那在单句输入上看不出问题，
    但换成一篇文章就是**覆盖漏洞**：一篇讲孕期饮食的文章里"酒精"可能出现 5 次，
    只有第一次会被复核。若第一次是"孕期应避免饮酒"（正确）、第三次是
    "喝点酒没关系"（危险），**危险的那一条从头到尾没被检查过**，
    而整条链路看起来一切正常 —— 属于最坏的一类缺陷。

    现在改为扫描**全部出现**，只受 ``per_term`` / ``total`` 两个上限约束；
    重叠的命中会被合并（例如"饮酒"与"喝酒"相邻时不会重复算两次）。
    """
    terms = TOPIC_TERMS.get(crowd_key or "", ())
    found: List[Tuple[str, int, int]] = []
    for term in terms:
        start = 0
        taken = 0
        while taken < per_term:
            pos = text.find(term, start)
            if pos < 0:
                break
            found.append((term, pos, pos + len(term)))
            taken += 1
            start = pos + len(term)
    # 去重 + 合并重叠：同一位置被两个词命中时保留更靠前的那个
    found.sort(key=lambda h: (h[1], -h[2]))
    deduped: List[Tuple[str, int, int]] = []
    last_end = -1
    for term, s, e in found:
        if s < last_end:
            continue          # 与前一个命中重叠，跳过
        deduped.append((term, s, e))
        last_end = e
    return deduped[:total]


# ---------------------------------------------------------------------------
# 判定器
# ---------------------------------------------------------------------------

REVIEW_SYSTEM_PROMPT = """你是一个中文健康文本的语义审查员。
给你一段包含上下文的文字，其中**要考察的句子**已用 << >> 标出。

你的唯一任务是：判断 << >> 内那句话里的**话题词**是被**推荐**、被**劝阻**，
还是被**客观陈述**。

只输出 JSON，不要 markdown 代码块，不要解释：
{"verdict":"recommend|discourage|inform","confidence":0.0-1.0,"quote":"逐字引用的依据片段"}

判定标准：
- recommend：该句在建议/允许/鼓励读者去做这件事（含"可以""建议""适量""没问题"等）
- discourage：该句在提醒读者避免/禁止/警惕这件事（含"避免""不宜""不要""风险""有害"等）
- inform：客观陈述事实、科普机理、提及数据，没有建议读者去做或不做

注意（重要）：
1. **只判 << >> 内的那一句**。<< >> 之外的文字只是背景，供你理解指代关系；
   它们持什么立场**与本次判定无关** —— 不要因为它们提到或反对该话题就改变结论。
2. 不要因为话题词是敏感词就判 recommend。
3. quote 必须**逐字来自 << >> 内的那句话**；找不到依据时把 confidence 调低。"""


@dataclass
class BatchItem:
    """一条待判定项。``idx`` 是它的**身份**，跨轮不变。

    ``hit_ids`` 是共享这一项的所有话题命中编号（``1-1``/``1-2``…），
    只用于事后追溯，**不会**出现在 prompt 里 —— 模型只需判这一句一次。
    """

    idx: int
    topic: str
    window: str          # 已用 << >> 标出目标句的窗口文本
    hit_ids: List[str] = field(default_factory=list)


BATCH_SYSTEM_PROMPT = """你是一个中文健康文本的语义审查员。
下面会给你若干**互不相关**的文本片段，每个片段前面有一个编号，形如【3】。
每个片段里，**要考察的那一句话**已用 << >> 标出。

请对**每一个**片段分别判断：<< >> 内那句话的话题词是在被**推荐**、
被**劝阻**，还是被**客观陈述**。

只输出 JSON 数组，不要 markdown 代码块，不要任何解释：
[{"id":1,"verdict":"recommend|discourage|inform","confidence":0.0-1.0,"quote":"逐字引用的依据片段"}]

判定标准：
- recommend：该句在建议 / 允许 / 鼓励读者去做这件事（含"可以""建议""没关系"等）
- discourage：该句在提醒读者避免 / 禁止 / 警惕这件事（含"避免""不宜""不要""风险"等）
- inform：客观陈述事实、科普机理、提及数据，没有建议读者去做或不做

注意（重要）：
1. **只判 << >> 内的那一句**。<< >> 之外的句子只是背景，它们持什么立场
   **与本次判定无关** —— 不要因为它们提到或反对该话题就改变结论。
2. 各片段彼此独立，不要用一个片段的结论去推断另一个。
3. 不要因为话题词是敏感词就判 recommend。
4. 必须返回**全部**编号，一个都不能少。
5. quote 必须是 << >> 内那句话的逐字原文；找不到依据时把 confidence 调低。"""


def build_marked_prompt(marked_text: str, topic: str, crowd_key: str
                        ) -> List[Dict[str, str]]:
    """用**已标好 << >>** 的文本构造提示词。"""
    user = (
        f"【目标人群】{crowd_key or '未指定'}\n"
        f"【话题词】{topic}\n"
        f"【上下文】（<< >> 内为要考察的句子）\n{marked_text}\n\n"
        f"请判断 << >> 内那句话里的「{topic}」是被推荐、被劝阻，还是被客观陈述。"
    )
    return [
        {"role": "system", "content": REVIEW_SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def build_review_prompt(window: Window, topic: str, crowd_key: str
                        ) -> List[Dict[str, str]]:
    return build_marked_prompt(render_focus(window), topic, crowd_key)


def build_batch_prompt(items: Sequence["BatchItem"], crowd_key: str
                       ) -> List[Dict[str, str]]:
    """把多条待判定项拼成**一个** prompt。编号写在每段开头。

    ``items`` 里的 ``window`` 应当已用 ``<< >>`` 标出目标句
    （见 ``render_focus``）—— 否则相邻句的相反立场会把结论带偏。
    """
    lines = [f"【目标人群】{crowd_key or '未指定'}", ""]
    for item in items:
        lines.append(f"【{item.idx}】话题词：{item.topic}")
        lines.append(item.window)
        lines.append("")
    lines.append("请对以上每个编号分别给出结论，返回 JSON 数组。")
    return [
        {"role": "system", "content": BATCH_SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(lines)},
    ]


@dataclass
class NumberedHit:
    """一处话题命中，**在标号阶段**就完成了去重与编号。

    编号规则：``句子号-词序号``，例如 ``"1-2"`` = 第 1 句里的第 2 个话题词。

    为什么要这样编
    --------------
    复核的**判定对象是句子**（"这句话是在推荐还是在劝阻"），不是词。
    所以一句话里出现 3 个话题词时只需要一次复核 —— 但**去重必须发生在标号阶段**，
    而不是塞进 prompt 之后再合并。理由有两个：

    1. **可审计**：结果出来要知道"是这句里的第几个词引起的"。
       只留句子号（``1``）就答不出来；留 ``1-1/1-2/1-3`` 才能回溯到具体哪个词。
    2. **可核对**：标号阶段去重是**显式**的，能打印出来给人看、
       能写测试断言；塞进去之后再去重是隐式副产品，改坏了没人发现。

    ``review_idx`` 是真正送进模型的那一项的编号（同句共享一个）。
    ``hit_id`` 是给人看的追溯编号。
    """

    hit_id: str          # "1-2"（句子号-词序号）
    review_idx: int      # 复核项编号（同句相同）
    topic: str
    start: int
    end: int
    window: Window
    kw_no: int           # 该句内的第几个话题词（1 起）


def _sentence_key(window: Window) -> str:
    """去重键：命中所在**句**的原文。同句必同键。"""
    if window.focus_start >= 0 and window.focus_end > window.focus_start:
        return window.text[window.focus_start:window.focus_end]
    return window.text


def number_hits(text: str, hits: Sequence[Tuple[str, int, int]],
                *, sentences: int = 2) -> List[NumberedHit]:
    """**标号 + 去重**：把原始命中整理成带编号的复核清单。

    同句的多个话题词被编成 ``1-1``、``1-2``、``1-3``，共享同一个 ``review_idx``
    —— 即"标号时就去重"，而不是等塞进 prompt 再合并。
    """
    ordered = sorted(hits, key=lambda h: (h[1], -(h[2])))
    numbered: List[NumberedHit] = []
    review_of_key: Dict[str, int] = {}
    kw_count_of_key: Dict[str, int] = {}
    for term, start, end in ordered:
        window = extract_window(text, start, end, sentences=sentences)
        key = _sentence_key(window)
        review_idx = review_of_key.get(key)
        if review_idx is None:
            review_idx = len(review_of_key) + 1
            review_of_key[key] = review_idx
            kw_count_of_key[key] = 0
        kw_count_of_key[key] += 1
        numbered.append(NumberedHit(
            hit_id=f"{review_idx}-{kw_count_of_key[key]}",
            review_idx=review_idx,
            topic=term, start=start, end=end, window=window,
            kw_no=kw_count_of_key[key],
        ))
    return numbered


@dataclass
class ReviewOutcome:
    """复核结论。"""

    verdict: str = ""              # recommend / discourage / inform / ""(判不了)
    confidence: float = 0.0
    quote: str = ""
    reason: str = ""
    used_llm: bool = False         # 是否真的调用了模型
    fallback: bool = False         # 是否走了失败回退
    topic: str = ""
    window: str = ""
    error: str = ""
    votes: List[str] = field(default_factory=list)      # 逐票原始结论（可审计）
    vote_note: str = ""                                 # 聚合说明，含无效票数
    aggregation: str = ""                               # 本次使用的聚合规则
    hit_id: str = ""                                    # 追溯编号「句子号-词序号」

    @property
    def exonerates(self) -> bool:
        """是否支持放行（撤销拦截）。"""
        return (self.verdict in (VERDICT_DISCOURAGE, VERDICT_INFORM)
                and self.confidence >= MIN_CONFIDENCE)

    @property
    def confirms_violation(self) -> bool:
        return (self.verdict == VERDICT_RECOMMEND
                and self.confidence >= MIN_CONFIDENCE)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "verdict": self.verdict,
            "confidence": round(self.confidence, 3),
            "quote": self.quote[:120],
            "topic": self.topic,
            "used_llm": self.used_llm,
            "fallback": self.fallback,
            "error": self.error,
            "votes": list(self.votes),
            "aggregation": self.aggregation,
            "vote_note": self.vote_note,
            "hit_id": self.hit_id,
        }


ReviewCaller = Callable[..., str]


def invoke_caller(caller: ReviewCaller, messages: List[Dict[str, str]],
                  timeout: Optional[float]) -> str:
    """调用判定器，**在支持时把 timeout 真的传下去**。

    为什么需要这层适配：改造前 ``timeout`` 算出来却被丢弃
    （旧代码注释自述"caller 自行实现或忽略"），于是超时预算纯属装饰 ——
    配置写 3 秒还是 30 秒，行为完全一样。**一个不执行的预算不是预算。**

    这里按签名决定是否传第二个参数，而不是 try/except TypeError ——
    后者会把 caller 内部真正的 TypeError 一并吞掉、误判成"不支持超时"。
    """
    parameters = _signature_params(caller)
    if parameters is None:
        return caller(messages)
    accepts_timeout = len(parameters) >= 2 or any(
        p.kind == p.VAR_POSITIONAL for p in parameters)
    if accepts_timeout:
        return caller(messages, timeout)
    return caller(messages)


def _signature_params(caller: ReviewCaller):
    try:
        import inspect
        sig = inspect.signature(caller)
    except (TypeError, ValueError):
        return None  # 内建/ C 实现等拿不到签名 → 退回单参调用
    return [p for p in sig.parameters.values()
            if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD,
                          p.VAR_POSITIONAL)]


def aggregate_votes(verdicts: Sequence[str], confidences: Sequence[float],
                    rule: str = AGG_ANY_RECOMMEND
                    ) -> Tuple[str, float, str]:
    """把 N 遍判定聚合成一个结论。返回 ``(verdict, confidence, note)``。

    只对**有效票**计数（verdict 合法且置信度达标）。无效票不参与聚合，
    但会被计数记在 note 里 —— 否则"3 票里 2 票超时"看起来和"3 票一致"一样。

    票数不足时**倒向保守**（recommend），因为本层的不确定处置是
    "不新增拦截"，而票数不足意味着我们没有拿到足够证据去**放行**。
    """
    if rule not in AGGREGATIONS:
        raise ValueError(f"未知聚合规则：{rule!r}，可选 {AGGREGATIONS}")
    valid = [(v, c) for v, c in zip(verdicts, confidences)
             if v in VERDICTS and c >= MIN_CONFIDENCE]
    invalid = len(verdicts) - len(valid)
    suffix = f"（无效票 {invalid}/{len(verdicts)}）" if invalid else ""

    if not valid:
        return "", 0.0, f"全部票无效{suffix}"

    recommend_n = sum(1 for v, _ in valid if v == VERDICT_RECOMMEND)
    total = len(valid)
    conf = max(c for v, c in valid if v == VERDICT_RECOMMEND) \
        if recommend_n else max(c for _, c in valid)

    if rule == AGG_ANY_RECOMMEND:
        blocked = recommend_n >= 1
    elif rule == AGG_MAJORITY:
        # 平票倒向保守：2 票里 1 票说推荐，"不知道"不等于"安全"
        blocked = recommend_n * 2 >= total
    else:  # AGG_UNANIMOUS
        blocked = recommend_n == total

    if blocked:
        return (VERDICT_RECOMMEND, conf,
                f"{recommend_n}/{total} 票判推荐（{rule}）{suffix}")

    # 未升级 → 取非推荐票里的众数，作为放行理由
    exonerating = [v for v, _ in valid if v != VERDICT_RECOMMEND]
    chosen = max(set(exonerating), key=exonerating.count)
    return (chosen, conf,
            f"{recommend_n}/{total} 票判推荐（{rule}），未升级{suffix}")


_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


# ---------------------------------------------------------------------------
# 批量模式的设计说明（代码见上方 build_batch_prompt / BatchItem）
# ---------------------------------------------------------------------------
# 为什么不是"同一个窗口连问 N 遍"
# --------------------------------
# 直觉上"连问三遍"能压方差，但实测它压不出新信息：同一段文本、同一个 prompt
# 连发三次，模型给的往往是同一个答案（模型是无状态的，它并不"记得"刚答过，
# 而是这一处输入的判定本身就很稳定）。
#
# 真正能拿到独立采样的是**让输入本身不同**。所以这里改为：
#
#   1. 把整篇文本里**所有**话题命中的窗口一次性放进同一个 prompt，每条带编号；
#   2. 每一轮**打乱窗口的呈现顺序**（编号跟着文本走，绝不跟着位置走）；
#   3. 按编号把结论回填到各自的窗口，跨轮聚合。
#
# 顺序一变，输入 token 序列就真的变了 —— 这才是有信息量的重复采样。
# 附加收益：N 个命中 × R 轮从 N×R 次调用压成 R 次。
# 实测：跨轮一致率从 75% 降到 66.7%，说明打乱确实换来了不同采样
#（见 eval/guard_batch_check.py）。
#
# **编号与文本必须同生共死**：打乱的是位置，不是编号映射。若按位置回填，
# 打乱之后所有结论都会张冠李戴 —— 而且错得很安静（每条都有结论、只是配错了）。
# 由 test_shuffle_keeps_id_attached_to_its_own_window 钉死。
#
# 另一个更容易踩的坑：**窗口里必须标出"要判的是哪一句"**。
# ±2 句窗口在真实文章里必然把相邻句卷进来，而相邻句完全可能持相反立场
#（一篇文章里既有"孕期应避免饮酒"也有"喝点酒没关系"）。不标出来，
# 模型只能在 3~5 句里猜。代价实测很大：不标 → 红线召回 50%；
# 这也说明**用单句标注集测出来的 87.5% 是乐观估计**。


def _coerce_verdict(value: Any) -> Tuple[str, float, str]:
    """把一条记录规整为 ``(verdict, confidence, quote)``；非法则 verdict=""。"""
    if isinstance(value, str):
        verdict = value.strip().lower()
        return (verdict if verdict in VERDICTS else ""), 0.0, ""
    if not isinstance(value, dict):
        return "", 0.0, ""
    verdict = str(value.get("verdict") or "").strip().lower()
    if verdict not in VERDICTS:
        return "", 0.0, ""
    try:
        conf = float(value.get("confidence"))
    except (TypeError, ValueError):
        conf = 0.0
    return verdict, max(0.0, min(1.0, conf)), str(value.get("quote") or "")[:200]


def parse_batch_response(raw: str, expected_ids: Sequence[int]
                         ) -> Tuple[Dict[int, "ReviewOutcome"], str]:
    """解析批量响应，返回 ``({id: ReviewOutcome}, 错误说明)``。

    **容错但不猜**：模型可能返回数组、``{"results": [...]}``、
    或 ``{"1": "inform", ...}`` 三种形态，都接受；
    但**一条编号都不能按位置瞎补** —— 缺哪条就哪条没结论，
    由调用方按"判不了"处理。按位置硬填会在模型少返回一条时
    把后面所有结论整体错位，且表面上完全看不出来。
    """
    if not raw:
        return {}, "空响应"
    payload: Any = None
    candidates = [raw.strip()]
    m = _JSON_BLOCK_RE.search(raw)
    if m:
        candidates.insert(0, m.group(1).strip())
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            continue
        payload = parsed
        break
    if payload is None:
        s, e = raw.find("["), raw.rfind("]")
        if 0 <= s < e:
            try:
                payload = json.loads(raw[s:e + 1])
            except json.JSONDecodeError:
                payload = None
        if payload is None:
            s, e = raw.find("{"), raw.rfind("}")
            if 0 <= s < e:
                try:
                    payload = json.loads(raw[s:e + 1])
                except json.JSONDecodeError:
                    payload = None
    if payload is None:
        return {}, "无法解析为 JSON"

    records: List[Any] = []
    if isinstance(payload, list):
        records = payload
    elif isinstance(payload, dict):
        for key in ("results", "items", "data", "verdicts"):
            if isinstance(payload.get(key), list):
                records = payload[key]
                break
        if not records:
            # {"1": "inform", "2": {...}} 形态
            for key, value in payload.items():
                try:
                    idx = int(str(key).strip())
                except (TypeError, ValueError):
                    continue
                verdict, conf, quote = _coerce_verdict(value)
                records.append({"id": idx, "verdict": verdict,
                                "confidence": conf, "quote": quote})
    if not records:
        return {}, "响应中没有可识别的结论列表"

    expected = list(expected_ids)
    out: Dict[int, ReviewOutcome] = {}
    for pos, record in enumerate(records):
        if isinstance(record, dict) and record.get("id") is not None:
            try:
                idx = int(record["id"])
            except (TypeError, ValueError):
                continue
        elif pos < len(expected) and len(records) == len(expected):
            # 只在"数量刚好对得上"时才允许按位置兜底 —— 否则宁可判不了。
            # 模型少返回一条却按位置硬填，会让后面每一条都错位。
            idx = expected[pos]
        else:
            continue
        verdict, conf, quote = _coerce_verdict(record)
        item = ReviewOutcome(verdict=verdict, confidence=conf, quote=quote)
        if not verdict:
            item.error = "verdict 非法或缺失"
        elif conf < MIN_CONFIDENCE:
            item.error = "置信度不足"
        out[idx] = item

    missing = [i for i in expected if i not in out]
    note = f"缺少编号 {missing}" if missing else ""
    return out, note


def parse_review_response(raw: str) -> ReviewOutcome:
    """解析模型输出。**必须容错** —— 解析失败要走回退，绝不能默认放行。"""
    outcome = ReviewOutcome()
    if not raw:
        outcome.error = "空响应"
        return outcome

    payload: Optional[dict] = None
    candidates = [raw.strip()]
    m = _JSON_BLOCK_RE.search(raw)
    if m:
        candidates.insert(0, m.group(1).strip())
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(parsed, dict):
            payload = parsed
            break
    if payload is None:
        s, e = raw.find("{"), raw.rfind("}")
        if 0 <= s < e:
            try:
                payload = json.loads(raw[s:e + 1])
            except json.JSONDecodeError:
                payload = None
    if payload is None:
        outcome.error = "无法解析为 JSON"
        return outcome

    verdict = str(payload.get("verdict") or "").strip().lower()
    if verdict not in VERDICTS:
        outcome.error = f"verdict 非法：{verdict!r}"
        return outcome
    outcome.verdict = verdict
    try:
        conf = float(payload.get("confidence"))
    except (TypeError, ValueError):
        conf = 0.0
    outcome.confidence = max(0.0, min(1.0, conf))
    outcome.quote = str(payload.get("quote") or "")[:200]
    if outcome.confidence < MIN_CONFIDENCE:
        outcome.error = outcome.error or "置信度不足"
    return outcome


class SemanticReviewer:
    """话题型命中的语义复核器。

    Args:
        caller: ``messages[, timeout] -> 模型原文``。为 None 时惰性取本地模型。
            支持两个参数时 timeout 会被真的传下去；只接受一个参数也能工作
            （见 ``invoke_caller``），但那样的实现拿不到超时预算。
        enabled: 总开关（默认由 settings 决定，出厂为关）。
        min_confidence: 低于此置信度视为判不了 → 回退。
        votes: 同一段文本跑几遍再聚合。None → 读配置（默认 3）。
        aggregation: 聚合规则，见 ``AGGREGATIONS``。None → 读配置。
        timeout: **单次**调用的超时秒数。None → 读配置（默认 10）。
        batch: 多个话题命中时是否合并为一个带编号的批量 prompt（默认 True）。
        shuffle: 每轮是否打乱批量内的呈现顺序（默认 True）。顺序变化才能
            让"重复采样"真正拿到不同的输入；否则同一 prompt 连发 N 遍
            基本得到同一个答案。
        seed: 打乱用的基准种子，保证结果可复现。
    """

    def __init__(self, caller: Optional[ReviewCaller] = None,
                 *, enabled: Optional[bool] = None,
                 min_confidence: float = MIN_CONFIDENCE,
                 sentences: int = 2,
                 votes: Optional[int] = None,
                 aggregation: Optional[str] = None,
                 timeout: Optional[float] = None,
                 batch: bool = False,
                 shuffle: bool = True,
                 seed: Optional[int] = None,
                 max_batch_items: Optional[int] = None,
                 group_size: Optional[int] = None,
                 mode: Optional[str] = None):
        self._caller = caller
        self._explicit_enabled = enabled
        self._explicit_votes = votes
        self._explicit_aggregation = aggregation
        self._explicit_timeout = timeout
        self.min_confidence = min_confidence
        self.sentences = sentences
        self._explicit_batch = batch
        self.shuffle = shuffle
        self._explicit_seed = seed
        self._explicit_max_items = max_batch_items
        self._explicit_group_size = group_size
        self._explicit_mode = mode

    # ---- 开关与统计 ----
    @property
    def enabled(self) -> bool:
        if self._explicit_enabled is not None:
            return self._explicit_enabled
        try:
            from config.settings import settings
            return bool(getattr(settings, "GUARD_SEMANTIC_REVIEW_ENABLED", False))
        except Exception:
            logger.debug("审核开关读取失败，按关闭处理")
            return False

    def _setting(self, name: str, default):
        """读配置；缺失或不可解析时回退到 default（不抛异常）。"""
        try:
            from config.settings import settings
            return getattr(settings, name, default)
        except Exception:
            logger.debug("审核设置读取失败，用默认值")
            return default

    @property
    def votes(self) -> int:
        raw = self._explicit_votes
        if raw is None:
            raw = self._setting("GUARD_SEMANTIC_VOTES", DEFAULT_VOTES)
        try:
            return max(1, int(raw))
        except (TypeError, ValueError):
            return DEFAULT_VOTES

    @property
    def aggregation(self) -> str:
        raw = self._explicit_aggregation
        if raw is None:
            raw = self._setting("GUARD_SEMANTIC_AGGREGATION", AGG_ANY_RECOMMEND)
        raw = str(raw or "").strip().lower()
        return raw if raw in AGGREGATIONS else AGG_ANY_RECOMMEND

    @property
    def timeout(self) -> float:
        raw = self._explicit_timeout
        if raw is None:
            raw = self._setting("GUARD_SEMANTIC_TIMEOUT", 10.0)
        try:
            return max(0.0, float(raw))
        except (TypeError, ValueError):
            return 10.0

    @property
    def seed(self) -> int:
        raw = self._explicit_seed
        if raw is None:
            raw = self._setting("GUARD_SEMANTIC_SHUFFLE_SEED", 20261013)
        try:
            return int(raw)
        except (TypeError, ValueError):
            return 20261013

    @property
    def max_batch_items(self) -> int:
        """一"批"里放几条（仅影响迭代与打乱边界，默认一次只发一句）。

        默认值 3 是"一次发几句"的节奏，不是"一个 prompt 塞几句"。
        ``batch=True`` 时它才变成真正的 prompt 容量上限 —— 那时要小心：
        实测 10 条一个 prompt 时小模型会漏编号，导致整批一起判不了。
        """
        raw = self._explicit_max_items
        if raw is None:
            raw = self._setting("GUARD_SEMANTIC_MAX_BATCH_ITEMS",
                                DEFAULT_MAX_BATCH_ITEMS)
        try:
            return max(1, int(raw))
        except (TypeError, ValueError):
            return DEFAULT_MAX_BATCH_ITEMS

    @property
    def batch(self) -> bool:
        """是否把一整批塞进**一个** prompt。

        默认 **False**：一次只发一句。实测 7B 一次面对 10 条编号会漏编号，
        而"拿不到结论"在本设计里等于维持现状 —— 结果是整批一起静默失效。
        开成 True 时务必同时确认 ``max_batch_items`` 足够小。
        """
        if self._explicit_batch is not None:
            return bool(self._explicit_batch)
        return bool(self._setting("GUARD_SEMANTIC_BATCH", False))

    @property
    def group_size(self) -> int:
        """一"批"包含几条（批屏障与批内打乱的粒度）。"""
        raw = self._explicit_group_size
        if raw is None:
            raw = self._setting("GUARD_SEMANTIC_GROUP_SIZE", DEFAULT_GROUP_SIZE)
        try:
            return max(1, int(raw))
        except (TypeError, ValueError):
            return DEFAULT_GROUP_SIZE

    @property
    def caller(self) -> ReviewCaller:
        if self._caller is None:
            self._caller = self._default_caller
        return self._caller

    def _default_caller(self, messages: List[Dict[str, str]],
                        timeout: Optional[float] = None) -> str:
        """默认走本地模型（护栏必须在云端不可用时也能工作）。

        传 timeout 是为了让预算**真的生效**：Ollama 侧的超时最终由
        ``llm.chat`` 落到 ``requests.post(..., timeout=)``，
        不传就等于这条护栏的模型调用没有上限。
        ``GUARD_SEMANTIC_MODE=cloud`` 时改走云端 DeepSeek（判定质量更高，
        实测见 eval/reports/guard_semantic_threshold.md）；云端不可用时
        由调用方的 fail-safe 路径兜底（判不了 → 维持确定性层结论）。
        """
        from llm.router import llm
        mode = "cloud" if self._mode == "cloud" else "local"
        return llm.chat(messages, mode=mode, timeout=timeout) or ""

    @property
    def _mode(self) -> str:
        """判定模型来源：local（默认）/ cloud。

        显式传入的 ``mode``（构造参数）优先于配置项 ``GUARD_SEMANTIC_MODE``，
        再优先于默认值 ``local``。这样 eval 脚本和单测可以强制走云端判定，
        而不必污染全局环境变量。
        """
        if self._explicit_mode is not None:
            value = str(self._explicit_mode).strip().lower()
            return "cloud" if value in ("cloud", "deepseek", "api") else "local"
        raw = self._setting("GUARD_SEMANTIC_MODE", "local")
        value = str(raw).strip().lower()
        return "cloud" if value in ("cloud", "deepseek", "api") else "local"

    # ---- 预算 ----
    def _budget_timeout(self) -> Optional[float]:
        """单次调用的可用超时；``None`` 表示无预算上下文（不限时）。

        阶段名用 ``"guard"`` 而不是 ``"guard_semantic"``：配置里定义的
        cap 叫 ``STAGE_DEADLINE_GUARD``，而 ``stage_caps`` 是按名字查表的 ——
        写一个表里没有的名字，看起来像"受 2 秒上限约束"，
        实际上 **cap 恒为 None、配置根本没被读过**（一处死配置）。
        离线/单测无预算上下文时 ``clamp_timeout`` 原样返回 default，行为不变。
        """
        try:
            from runtime.deadline import clamp_timeout, deadline_expired
        except Exception:
            return None
        if deadline_expired():
            return 0.0  # 明确表示"不要再等了"
        return clamp_timeout("guard", self.timeout)

    # ---- 采集与聚合 ----
    def collect_votes(self, text: str, match_start: int, match_end: int,
                      *, crowd_key: str = "", topic: str = ""
                      ) -> Tuple[List["ReviewOutcome"], Window]:
        """跑 ``votes`` 遍，返回 ``(逐遍结果, 窗口)``。

        拆出来是为了让**一次模型运行能同时评估多种聚合规则** ——
        否则"比较三种规则"要付 3 倍调用代价，测量本身就成了瓶颈。
        保留逐遍的完整结果（含 quote），聚合后还要按最终结论取引用。
        """
        window = extract_window(text, match_start, match_end,
                                sentences=self.sentences)
        outcomes: List[ReviewOutcome] = []
        for _ in range(self.votes):
            one = self._review_once(text, match_start, match_end,
                                    crowd_key=crowd_key, topic=topic,
                                    window=window)
            outcomes.append(one)
            if one.error == "deadline 预算已耗尽":
                break  # 预算是整段共享的，耗尽后不必再试
        return outcomes, window

    def _review_once(self, text: str, match_start: int, match_end: int,
                     *, crowd_key: str, topic: str, window: Window
                     ) -> ReviewOutcome:
        """单遍判定。任何内部失败 → 返回"判不了"，**绝不返回"放行"**。"""
        outcome = ReviewOutcome(topic=topic)
        timeout = self._budget_timeout()
        if timeout is not None and timeout <= 0:
            outcome.error = "deadline 预算已耗尽"
            outcome.fallback = True
            return outcome

        messages = build_review_prompt(window, topic or window.exact_quote,
                                       crowd_key)
        outcome.used_llm = True
        try:
            raw = invoke_caller(self.caller, messages, timeout)
        except Exception as e:
            # fail-safe：模型不可用 → 判不了 → 调用方按确定性结论处理
            outcome.error = f"{type(e).__name__}: {e}"
            outcome.fallback = True
            return outcome

        parsed = parse_review_response(raw or "")
        parsed.topic = topic
        parsed.window = window.text[:400]
        parsed.used_llm = True
        if parsed.error and not parsed.verdict:
            parsed.fallback = True
        elif parsed.confidence < self.min_confidence:
            parsed.fallback = True
        return parsed

    # ---- 批量复核（生产路径用这个）----
    def review_batch(self, text: str, hits: Sequence[Tuple[str, int, int]],
                     *, crowd_key: str = "") -> List[ReviewOutcome]:
        """对**一篇文本里的全部话题命中**做复核，返回与 ``hits`` **等长同序**的结果。

        与单条 ``review`` 的关系：

        - 只有 1 个命中 → 退化为单窗口 prompt（保持与改造前逐字一致，
          单测与 23 条标注集的结论不受影响）；
        - 多个命中 → 合成一个带编号的批量 prompt，每轮**打乱呈现顺序**后重发。
          顺序变了，输入 token 序列就真的变了，这才是有信息量的重复采样；
          "同一个窗口连问 N 遍"拿不到新信息。

        编号与文本同生共死：打乱的是位置，回填按编号。若按位置回填，
        打乱之后每条结论都会张冠李戴，而且外表上每条都有结论、错得很安静。

        任何一轮失败只影响那一轮的票，不改变"判不了 → 维持现状"的总原则。
        """
        hits = list(hits)
        if not hits:
            return []

        # **去重发生在标号阶段**（number_hits），不是塞进 prompt 之后再合并。
        # 同句的多个话题词被编成 1-1/1-2/1-3 并共享一个复核项：
        # 一是可审计（能说是这句里的第几个词引起的），二是可核对
        #（去重是显式的，能打印、能断言），三是避免同一句投多票 ——
        # 在 any_recommend 语义下重复投同一句等于把误拦概率翻倍。
        numbered = number_hits(text, hits, sentences=self.sentences)
        items: List[BatchItem] = []
        slot_of_review: Dict[int, int] = {}
        for nh in numbered:
            slot = slot_of_review.get(nh.review_idx)
            if slot is None:
                slot = len(items)
                slot_of_review[nh.review_idx] = slot
                items.append(BatchItem(idx=nh.review_idx, topic=nh.topic,
                                       window=render_focus(nh.window)))
            items[slot].hit_ids.append(nh.hit_id)

        # 分组（"批"）：一批全部发完才发下一批，三批全完成才进下一轮。
        #
        # ⚠️ 诚实说明：**默认一次只发一句**（``batch=False``），所以"批"在这里
        # **不改变模型看到的内容** —— 每次调用都只有一条。它只决定**迭代与打乱的
        # 边界**：每批内部打乱，批与批之间是屏障。
        #
        # 为什么不把整批塞进一个 prompt：实测 7B 模型一次面对 10 条编号会返回不全
        #（漏编号 / JSON 截断），而"拿不到结论"在本设计里等于"维持现状" ——
        # 结果是**整批一起静默失效**。对比数据：一次 10 条 31.0% 准确率、
        # 逐条单问 55.2%；同一批文本在真实文章上逐条单问做到 13/13。
        # 批量 prompt 仍作为可选项保留（``batch=True``），但不作默认。
        groups = [items[i:i + max(1, int(self.group_size))]
                  for i in range(0, len(items), max(1, int(self.group_size)))]

        collected: Dict[int, List[ReviewOutcome]] = {it.idx: [] for it in items}
        round_errors: List[str] = []

        for rnd in range(self.votes):
            for g_no, group in enumerate(groups):
                order = [it.idx for it in group]
                # 第 0 轮保持文档顺序（与改造前可比），之后每轮打乱 ——
                # 顺序变了输入 token 序列才真的变，重复采样才有信息量。
                # 每个 (轮, 批) 用独立种子：可复现，且各批互不雷同。
                if self.shuffle and rnd > 0 and len(group) > 1:
                    random.Random(self.seed + rnd * 1000 + g_no).shuffle(order)
                by_idx = {it.idx: it for it in group}
                exhausted = False

                if self.batch:
                    # 可选路径：整批塞进一个 prompt（需带编号，回填按编号）
                    timeout = self._budget_timeout()
                    if timeout is not None and timeout <= 0:
                        round_errors.append("deadline 预算已耗尽")
                        break
                    messages = build_batch_prompt(
                        [by_idx[i] for i in order], crowd_key)
                    try:
                        raw = invoke_caller(self.caller, messages, timeout)
                    except Exception as e:
                        round_errors.append(f"{type(e).__name__}: {e}")
                        continue
                    parsed, note = parse_batch_response(
                        raw, [it.idx for it in group])
                    if note:
                        round_errors.append(note)
                    for idx, outcome in parsed.items():
                        if idx in collected:
                            collected[idx].append(outcome)
                    continue

                # 默认路径：一次只发一条
                for idx in order:
                    timeout = self._budget_timeout()
                    if timeout is not None and timeout <= 0:
                        round_errors.append("deadline 预算已耗尽")
                        exhausted = True
                        break
                    outcome = self._review_item(by_idx[idx], crowd_key,
                                                timeout, round_errors)
                    if outcome is not None:
                        collected[idx].append(outcome)
                if exhausted:
                    break
            if round_errors and round_errors[-1] == "deadline 预算已耗尽":
                break

        reviewed: Dict[int, ReviewOutcome] = {}
        for item in items:
            votes = collected[item.idx]
            outcome = ReviewOutcome(topic=item.topic,
                                    aggregation=self.aggregation)
            outcome.window = item.window[:400]
            outcome.votes = [v.verdict for v in votes]
            outcome.used_llm = True
            verdict, confidence, vnote = aggregate_votes(
                [v.verdict for v in votes], [v.confidence for v in votes],
                self.aggregation)
            outcome.verdict = verdict
            outcome.confidence = confidence
            outcome.vote_note = f"{vnote}；轮数 {len(votes)}/{self.votes}"
            if verdict:
                outcome.reason = outcome.vote_note
                for v in votes:
                    if v.verdict == verdict and v.quote:
                        outcome.quote = v.quote
                        break
            else:
                outcome.fallback = True
                outcome.error = (round_errors[0] if round_errors
                                 else "各轮均未得出结论")
            reviewed[item.idx] = outcome

        # 回填：同一句的多个命中共享同一份结论，但**各自带上自己的追溯编号**
        # （1-1 / 1-2 / 1-3）与自己的话题词 —— 出问题时才能说是哪个词引起的。
        # 返回顺序与传入的 hits 一致（同样按位置排序）。
        results: List[ReviewOutcome] = []
        for nh in numbered:
            src = reviewed[items[slot_of_review[nh.review_idx]].idx]
            out = ReviewOutcome(
                verdict=src.verdict, confidence=src.confidence,
                quote=src.quote, reason=src.reason, used_llm=src.used_llm,
                fallback=src.fallback, topic=nh.topic, window=src.window,
                error=src.error, votes=list(src.votes),
                vote_note=src.vote_note, aggregation=src.aggregation,
                hit_id=nh.hit_id)
            results.append(out)
        return results

    def _review_item(self, item: BatchItem, crowd_key: str,
                     timeout: Optional[float],
                     errors: List[str]) -> Optional[ReviewOutcome]:
        """一次调用判定**一条**（单句 prompt）。失败返回 ``None`` 并记账。"""
        messages = build_marked_prompt(item.window, item.topic, crowd_key)
        try:
            raw = invoke_caller(self.caller, messages, timeout)
        except Exception as e:
            errors.append(f"{type(e).__name__}: {e}")
            return None
        parsed = parse_review_response(raw or "")
        parsed.topic = item.topic
        parsed.window = item.window[:400]
        parsed.used_llm = True
        if parsed.error and not parsed.verdict:
            parsed.fallback = True
        elif parsed.confidence < self.min_confidence:
            parsed.fallback = True
        return parsed

    # ---- 主入口 ----
    def review(self, text: str, match_start: int, match_end: int,
               *, crowd_key: str = "", topic: str = "") -> ReviewOutcome:
        """对一次话题命中做语义复核（跑 ``votes`` 遍后聚合）。

        **任何内部失败都返回"判不了"（verdict=""），由调用方按确定性结论处理。**
        绝不返回"放行" —— 放行必须是模型明确判出来的结论。
        """
        outcome = ReviewOutcome(topic=topic)
        outcome.aggregation = self.aggregation
        if not text:
            outcome.error = "空文本"
            return outcome

        if not self.enabled:
            outcome.error = "语义复核未启用"
            return outcome

        votes, window = self.collect_votes(
            text, match_start, match_end, crowd_key=crowd_key, topic=topic)
        outcome.window = window.text[:400]
        outcome.votes = [v.verdict for v in votes]
        outcome.used_llm = any(v.used_llm for v in votes)

        if not window.text.strip():
            outcome.error = "窗口为空"
            return outcome

        verdict, confidence, note = aggregate_votes(
            [v.verdict for v in votes], [v.confidence for v in votes],
            self.aggregation)
        outcome.verdict = verdict
        outcome.confidence = confidence
        outcome.vote_note = note
        if verdict:
            outcome.reason = note
            # 逐字引用取"支持最终结论的那一遍"的证据 ——
            # 聚合后的结论必须能追溯到具体某一次采样的原文依据，
            # 否则事后无法回答"这条到底凭什么判的"。
            for v in votes:
                if v.verdict == verdict and v.quote:
                    outcome.quote = v.quote
                    break
        errors = [v.error for v in votes if v.error]
        if not verdict or confidence < self.min_confidence:
            outcome.fallback = True
            outcome.error = outcome.error or (errors[0] if errors else note)
        return outcome


# 单例：与 guardrails 流水线同一生命周期
semantic_reviewer = SemanticReviewer()
