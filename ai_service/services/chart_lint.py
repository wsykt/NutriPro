"""图表块（```chart）的归一化与校验

为什么需要这一层
----------------
正文里的图表是**模型写数据、前端画图**：模型在 ```chart 块里交出
type / title / unit / source 和若干「名称 | 数值」行，前端 renderMarkdown
把它们画成内联 SVG。好处是改一个数就重画、打印不糊、不用生成图片资产。

但这条链路上有一个静默失败点：**前端解析不了的块会退回代码块**，
读者看到的就是一段裸露的反引号文本。生成侧目前不做任何图表校验，
所以"模型写歪了"要到人眼看页面时才会发现。

本模块只做四件事：
1. `normalize_block` —— 把常见的写法差异掰正（全角冒号、制表符、
   `|` 前后空格、`pie`/`column` 这类同义词、口径的别写、
   多余的空白行）
2. `lint_spec` / `lint_text` —— 按刊登标准检查每个块（类型、行数、单位、
   口径、来源、占比是否合计 100），产出 errors / warnings
3. 供 stage3 校验调用，把"图表不合格"从"看不见"变成"有输出"
4. 口径（basis）硬校验：**没写口径的图不许发布**——
   同一个 35，是每 100 克牛奶还是每一份牛肉，差出去一个量级；
   没有口径的数字读者无法判断大小（docs/12 第 6 节第 3 条第一步）

设计取舍：**只报警不改数**。数值是内容，脚本没有资格替作者算或补。
唯一允许的自动修正是不影响语义的格式问题（分隔符、大小写、同义词、口径归一）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

# 前端 CHART_TYPE_ALIAS 的镜像：这里认可的类型才画得出来
TYPE_ALIASES: Dict[str, str] = {
    "bar": "bar", "column": "bar", "hbar": "bar",
    "donut": "donut", "pie": "donut", "ring": "donut",
    "range": "range", "interval": "range", "band": "range",
}

# 三类图各自回答一个问题，选错类型等于让读者算一道没必要的题
TYPE_HINT = {
    "bar": "比较大小（谁多谁少）",
    "donut": "看构成（各占几成）",
    "range": "看区间（每天该吃多少）",
}

CHART_FENCE = re.compile(r"```chart[ \t]*\n(.*?)```", re.S)
KV_RE = re.compile(r"^(type|title|unit|basis|source|center|note|dataset_id|food_ids|nutrient)\s*[:：]\s*(.*)$", re.I)
NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")

MAX_ROWS = 8          # 超过 8 行不再是一张图，是一张表
MIN_ROWS = 2
MAX_TITLE_LEN = 40

# ===== 图表口径（basis）=====
# 同一个数字，口径不同含义完全不同：35 g 可能是每 100 克牛奶，也可能是一份牛肉。
# 所以 basis 是发布闸门的硬要求——先解决"写没写"，再解决"对不对"
# （数值与《中国食物成分表》对照是下一步，见 docs/12 第 6 节）。
BASIS_CANONICAL = ("每100克可食部", "每日", "每份")

# 模型的口径写法很随意（每100克 / per 100g / 每天 / 一份…）。
# 归一到三个规范值属于格式修正，不碰数字，符合本模块"只改格式"的边界。
BASIS_ALIASES: Dict[str, str] = {
    "每100克可食部": "每100克可食部",
    "每100克": "每100克可食部",
    "每100g": "每100克可食部",
    "100克": "每100克可食部",
    "100g": "每100克可食部",
    "per100g": "每100克可食部",
    "per100克": "每100克可食部",
    "每100克（可食部）": "每100克可食部",
    "每日": "每日",
    "每天": "每日",
    "perday": "每日",
    "每份": "每份",
    "一份": "每份",
    "perserving": "每份",
}


def canonical_basis(raw: str) -> str:
    """把口语化的口径写法归一到规范值；认不出的原样返回（交给 lint 提醒）"""
    key = re.sub(r"\s+", "", str(raw or "")).lower()
    if not key:
        return ""
    if key in BASIS_ALIASES:
        return BASIS_ALIASES[key]
    # 包含匹配：「每100克食物」这类带后缀的写法也认，别为一个字让人工返工。
    # 别名之间没有互相包含的歧义（三个规范值互不为子串），顺序只影响可读性。
    for alias in sorted(BASIS_ALIASES, key=len, reverse=True):
        if alias in key:
            return BASIS_ALIASES[alias]
    return str(raw).strip()


@dataclass
class ChartBlock:
    """一个 chart 块的解析结果（解析失败时 spec 为 None）"""

    raw: str
    spec: Optional[dict] = None
    issues: List[str] = field(default_factory=list)


@dataclass
class ChartReport:
    total: int = 0
    blocks: List[ChartBlock] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def summary(self) -> str:
        if self.total == 0:
            return "图表 0 个"
        if self.ok:
            return f"图表 {self.total} 个，全部可渲染" + (
                f"（{len(self.warnings)} 条提醒）" if self.warnings else ""
            )
        return f"图表 {self.total} 个，{len(self.errors)} 处错误"


def _to_num(cell: str) -> Optional[float]:
    m = NUM_RE.search(cell or "")
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:  # pragma: no cover - 正则已保证可转
        return None


def normalize_block(raw: str) -> str:
    """把块内文本归一成前端能稳定解析的形状。

    只改格式，不改数字和文字：
      - 全角竖线/逗号/冒号 → 半角
      - `type: PIE` → `type: donut`
      - 制表符、连续空格分隔的键值行 → 冒号
      - 行首尾空白、多余空行
    """
    lines: List[str] = []
    for line in (raw or "").splitlines():
        t = line.replace("｜", "|").replace("，", ",").replace("：", ":")
        t = t.replace("\t", " ").strip()
        if not t:
            continue
        # `名称|数值` 统一成 `名称 | 数值`，前端按 | 切，空格无所谓，
        # 但统一后人工审稿时更容易看懂
        if "|" in t and not KV_RE.match(t):
            cells = [c.strip() for c in t.split("|")]
            t = " | ".join(cells)
        kv = KV_RE.match(t)
        if kv and kv.group(1).lower() == "type":
            val = kv.group(2).strip().lower()
            t = f"type: {TYPE_ALIASES.get(val, val)}"
        elif kv and kv.group(1).lower() == "basis":
            # 口径归一：`basis: 每100克` → `basis: 每100克可食部`。
            # 认不出的写法原样留下，由 lint_spec 提醒，不在这里猜。
            canon = canonical_basis(kv.group(2))
            if canon:
                t = f"basis: {canon}"
        lines.append(t)
    return "\n".join(lines)


def parse_block(raw: str, min_rows: int = MIN_ROWS) -> Optional[dict]:
    """解析成 spec；行数不足或关键字段缺失时返回 None（与前端口径一致）。

    `min_rows` 默认取 `MIN_ROWS`，因为「能不能画成图」要求至少 2 行。
    但行数是**渲染判据**，不是「数值该不该核对」的判据：食物图表核对
    （`food_evidence.check_article_food_charts`）传 `min_rows=1`，
    让单行图也走 ID / 数值 / 用途检查，不再整块跳过（docs/349）。
    """
    spec: dict = {
        "type": "bar", "title": "", "unit": "", "basis": "",
        "source": "", "center": "", "note": "", "rows": [],
    }
    data_lines: List[str] = []
    for line in normalize_block(raw).splitlines():
        kv = KV_RE.match(line)
        if kv:
            key, val = kv.group(1).lower(), kv.group(2).strip()
            if key == "type":
                spec["type"] = TYPE_ALIASES.get(val.lower(), "bar")
            else:
                spec[key] = val
            continue
        data_lines.append(line)

    for line in data_lines:
        cells = [c.strip() for c in re.split(r"\s*[|,]\s*", line) if c.strip()]
        if len(cells) < 2:
            continue
        value = _to_num(cells[1])
        if value is None:
            continue
        if spec["type"] == "range":
            upper = _to_num(cells[2]) if len(cells) >= 3 else None
            if upper is None:
                continue
            spec["rows"].append({"label": cells[0], "value": min(value, upper), "max": max(value, upper)})
        else:
            spec["rows"].append({"label": cells[0], "value": value})

    return spec if len(spec["rows"]) >= min_rows else None


def lint_spec(spec: dict) -> Tuple[List[str], List[str]]:
    """检查单个图表，返回 (errors, warnings)"""
    errors: List[str] = []
    warnings: List[str] = []
    ctype = spec.get("type", "bar")
    rows = spec.get("rows", [])

    if ctype not in TYPE_HINT:
        errors.append(f"type「{ctype}」前端画不出来，只能用 {'/'.join(TYPE_HINT)}")
    if not spec.get("title"):
        errors.append("缺 title（这张图回答什么问题）")
    elif len(spec["title"]) > MAX_TITLE_LEN:
        warnings.append(f"title 超过 {MAX_TITLE_LEN} 字，图注会换行")
    if not spec.get("source"):
        errors.append("缺 source（数据出处）——正文里的图不允许没有来源")
    # 口径（basis）：同一个数字在不同口径下差一个量级，"35"是每 100 克还是
    # 每一份，读者无从判断。缺口径 = 这张图的数字不可读，按硬阻断处理。
    basis = (spec.get("basis") or "").strip()
    if not basis:
        errors.append(
            f"缺 basis（口径：{' / '.join(BASIS_CANONICAL)}）——没有口径，读者无法判断数字大小"
        )
    elif basis not in BASIS_CANONICAL:
        warnings.append(f"basis「{basis}」不是规范口径（{' / '.join(BASIS_CANONICAL)}），建议改写")
    # A valid enum alone is insufficient: time intervals cannot use a serving basis.
    unit = (spec.get("unit") or "").strip().lower()
    if unit in ("小时", "分钟", "秒", "h", "hour", "hours", "min", "minute", "minutes", "s") and basis in ("每份", "每100克可食部"):
        errors.append("时间单位与食物口径不匹配，请改为文字或有来源的时间说明表")
    # range 必须有单位，否则"1.0–1.2"读者不知道是克还是毫克
    if ctype == "range" and not spec.get("unit"):
        errors.append("range 图必须写 unit（g/kg、mg、μg 等）")
    if ctype == "bar" and not spec.get("unit"):
        warnings.append("bar 图建议写 unit，读者才知道 35 是克还是毫克")

    if len(rows) > MAX_ROWS:
        warnings.append(f"{len(rows)} 行超过 {MAX_ROWS} 行，改成表格更好读")

    labels = [r["label"] for r in rows]
    if len(set(labels)) != len(labels):
        errors.append("有重复的标签，图例/坐标轴会分不清谁是谁")

    for r in rows:
        if not str(r["label"]).strip():
            errors.append("有空标签的行")
        if r["value"] < 0:
            warnings.append(f"「{r['label']}」是负数，横向条形图的基线会看起来像正的")

    if ctype == "donut":
        total = sum(r["value"] for r in rows) or 0
        # 只有"看起来是占比"的块才检查合计：写克数的环形图不该被要求 100
        if spec.get("unit") in ("", "%", "％") and total and abs(total - 100) > 1:
            warnings.append(f"环形图合计 {total:g}，既不等于 100 又不带单位，读者不知道这是占比还是数量")

    if ctype == "range":
        same = [r for r in rows if r["value"] == r.get("max")]
        if same:
            warnings.append(f"{len(same)} 行的上下限相同，区间图会退化成一条点")

    return errors, warnings


# 两张图之间至少隔这么多正文字符，否则读者是在看图册不是在读文章
MIN_GAP_CHARS = 120


def lint_text(text: str) -> ChartReport:
    """检查一段正文里的全部 chart 块"""
    report = ChartReport()
    matches = list(CHART_FENCE.finditer(text or ""))

    # 相邻两图之间必须有正文：连排两张图，读者会觉得"这一段只有图"
    for prev, cur in zip(matches, matches[1:]):
        gap = (text or "")[prev.end():cur.start()].strip()
        if len(gap) < MIN_GAP_CHARS:
            report.warnings.append(
                f"两个图表之间只有 {len(gap)} 个字符，建议至少间隔约 {MIN_GAP_CHARS} 字"
            )

    for m in matches:
        report.total += 1
        raw = m.group(1)
        spec = parse_block(raw)
        block = ChartBlock(raw=raw, spec=spec)
        if spec is None:
            msg = f"第 {report.total} 个图表解析失败（至少要 2 行「名称 | 数值」）"
            block.issues.append(msg)
            report.errors.append(msg)
        else:
            errs, warns = lint_spec(spec)
            block.issues.extend(errs + warns)
            report.errors.extend(f"图表 {report.total}：{e}" for e in errs)
            report.warnings.extend(f"图表 {report.total}：{w}" for w in warns)
        report.blocks.append(block)
    return report


def normalize_article(text: str) -> str:
    """把全文的 chart 块统一格式（不动数字与文字）"""
    if not text or "```chart" not in text:
        return text or ""

    def _sub(m: "re.Match[str]") -> str:
        body = normalize_block(m.group(1))
        return f"```chart\n{body}\n```"

    return CHART_FENCE.sub(_sub, text)


# ===== 退化 range 图：改用证据表（生成侧拦截，而不是放宽闸门）=====
# 背景（docs/193 §5.1）：range 图的语义是"一条区间"，模型却会交出一行区间，
# 或者用「1.62 | 1.62」这种上下界相同的统计折点凑成第二行。
# 前端按行画区间带，这两种形状要么根本成不了图（<2 行），要么画出一条零宽度的
# 带、把"推荐范围"和"群体折点"混成同一种量。闸门拦得对，但产物不可用。
#
# 这里在**交付前**把不成立的 range 块改写成证据表：数字、单位、口径、来源
# 原样保留，只换表达形态。判定条件是"range 图是否成立"，与具体选题无关：
#   成立 = 至少 2 行数据，且每行都是完整区间（上限 > 下限）
# 其余一律不画图（只有一组区间 / 全是单点 / 区间与单点混排 / 缺上限）。
# 闸门规则不变：改写后如果仍留着不合格的 chart 块，照样判失败。

RANGE_REJECT_SINGLE = "只有一组区间，单行图在前端成不了图"
RANGE_REJECT_ALL_POINTS = "所有行的上下界相同，区间图会退化成零宽度的点"
RANGE_REJECT_MIXED = "区间与单点混排，range 渲染契约不允许混用两种统计量"
RANGE_REJECT_OPEN = "有数据行缺上限，无法构成区间"
RANGE_REJECT_UNPARSABLE = "有数据行的数值无法解析，无法构成区间"


def _raw_rows(raw: str) -> Tuple[Dict[str, str], List[List[str]]]:
    """宽松解析：返回 (键值行, 数据行原始单元格)

    与 `parse_block` 的区别是**不丢行、不套最少行数**——退化判定需要看到
    被丢弃的那一行（例如缺上限的行），否则会把它误判成"行数不够"。
    """
    meta: Dict[str, str] = {}
    rows: List[List[str]] = []
    for line in normalize_block(raw).splitlines():
        kv = KV_RE.match(line)
        if kv:
            meta[kv.group(1).lower()] = kv.group(2).strip()
            continue
        cells = [c.strip() for c in re.split(r"\s*[|,]\s*", line) if c.strip()]
        if len(cells) >= 2:
            rows.append(cells)
    return meta, rows


def _row_kind(cells: List[str]) -> str:
    """interval / point / open / invalid——只描述形状，不解释统计含义"""
    if len(cells) < 3:
        return "open"
    lower, upper = _to_num(cells[1]), _to_num(cells[2])
    if lower is None or upper is None:
        return "invalid"
    if lower == upper:
        return "point"
    return "interval"


def _range_reject_reason(kinds: List[str]) -> Optional[str]:
    if len(kinds) < MIN_ROWS:
        return RANGE_REJECT_SINGLE
    if "invalid" in kinds:
        return RANGE_REJECT_UNPARSABLE
    if "open" in kinds:
        return RANGE_REJECT_OPEN
    if all(kind == "point" for kind in kinds):
        return RANGE_REJECT_ALL_POINTS
    if "point" in kinds:
        return RANGE_REJECT_MIXED
    if not any(kind == "interval" for kind in kinds):
        return RANGE_REJECT_ALL_POINTS
    return None


def _rows_to_table(meta: Dict[str, str], rows: List[List[str]]) -> str:
    """把退化 range 块改写成证据表：数字原样搬过去，不计算、不补值"""
    unit = meta.get("unit", "")
    header = "| 条目 | 数值" + (f"（{unit}）" if unit else "") + " | 形态 |"
    lines = [header, "|---|---|---|"]
    for cells in rows:
        kind = _row_kind(cells)
        label = cells[0]
        if kind in ("interval", "point"):
            first, second = _to_num(cells[1]), _to_num(cells[2])
            if kind == "interval" and first is not None and second is not None and first > second:
                value = f"{cells[2]}—{cells[1]}"
            elif kind == "interval":
                value = f"{cells[1]}—{cells[2]}"
            else:
                value = cells[1]
        else:
            value = cells[1]
        shape = {"interval": "区间", "point": "单点（上下界相同，不是区间）",
                 "open": "缺上限", "invalid": "数值无法解析"}[kind]
        lines.append(f"| {label} | {value} | {shape} |")
    caption = []
    if meta.get("basis"):
        caption.append("口径：" + meta["basis"])
    if meta.get("source"):
        caption.append("来源：" + meta["source"])
    if meta.get("note"):
        caption.append("说明：" + meta["note"])
    body = "\n".join(lines)
    if caption:
        body += "\n\n" + "。".join(item.rstrip("。") for item in caption) + "。"
    return body


def repair_degenerate_range_charts(text: str) -> Tuple[str, dict]:
    """把不成立的 range 图改写成证据表（生成侧归一化，不调用模型）。

    只处理 `type: range`；bar / donut 的判定与改写不在本层。
    返回 (改写后正文, 记录)。记录进 result 便于审计，说明改在哪一块、为什么。
    """
    report: dict = {"repaired": 0, "items": []}
    if not text or "```chart" not in text:
        return text or "", report

    def _sub(match: "re.Match[str]") -> str:
        meta, rows = _raw_rows(match.group(1))
        ctype = TYPE_ALIASES.get(str(meta.get("type", "")).strip().lower(), "bar")
        if ctype != "range" or not rows:
            # 一个数据行都没有时原样留给闸门判失败：改写会变成空表，
            # 等于用"删掉图表"换"通过"，那是放宽而不是修复。
            return match.group(0)
        reason = _range_reject_reason([_row_kind(cells) for cells in rows])
        if reason is None:
            return match.group(0)
        report["repaired"] += 1
        report["items"].append({
            "reason": reason, "rows": len(rows),
            "title": meta.get("title", ""), "replaced_with": "evidence_table",
        })
        title = meta.get("title", "").strip()
        table = _rows_to_table(meta, rows)
        return (f"**{title}**\n\n{table}" if title else table)

    return CHART_FENCE.sub(_sub, text), report


_DEIXIS_PAIRS = (("图中", "表中"), ("上图", "上表"), ("本图", "本表"),
                 ("该图", "该表"), ("这张图", "这张表"))


def fix_dangling_chart_deixis(text: str) -> Tuple[str, int]:
    """整篇已无 chart 块时，把"图中/上图"改成"表中/上表"。

    图表被改写成证据表后，后一句"图中区间是…"就指空了。只在正文**不含任何**
    chart 块时执行：此时不存在可指的图，指代一定是悬空的，不会误改仍保留的图。
    只换指代词，不动数字、单位与结论。
    """
    if not text or "```chart" in text:
        return text or "", 0
    fixed, count = text, 0
    for old, new in _DEIXIS_PAIRS:
        hits = fixed.count(old)
        if hits:
            fixed = fixed.replace(old, new)
            count += hits
    return fixed, count


def expected_counts(length_type: str) -> int:
    """Evidence-first policy: no article length requires a minimum number of charts."""
    return 0


def check_counts(report: ChartReport, length_type: str) -> List[str]:
    """No minimum quota; malformed charts still fail lint_text independently."""
    return []


def lint_for_length(text: str, length_type: str) -> ChartReport:
    """内容 + 篇幅一起检查，给 stage3 用"""
    report = lint_text(text)
    for msg in check_counts(report, length_type):
        report.errors.append(msg)
    return report


def build_prompt_rules(with_tags: bool = True) -> str:
    """生成侧用的图表规则（单一事实源，pipeline 与 agent 都从这里取）

    with_tags=True 针对母稿流水线：**按板块放**是三档篇幅能同时成立的前提——
    母稿是三篇共用的，COMMON 区会被速读卡继承，图表放进该区，
    速读卡就跟着有图，和"0 张"直接冲突。

    with_tags=False 给单篇生成器（agent/article_generate.py），
    它没有【#标签#】结构，讲板块归属只会让模型困惑。
    """
    placement = """- 放哪：速读卡由「共识基础内容」拼成，所以【#COMMON_BEGIN#】…【#COMMON_END#】区间内**不得出现图表**；
  有数据依据的图可放进【#DEEP_PLUS_BEGIN#】…【#DEEP_PLUS_END#】或【#DEBATE_ZONE_BEGIN#】…【#DEBATE_ZONE_END#】；不设最低图数，允许0张。
""" if with_tags else """- 张数：按可核验数据决定，允许0张；不为篇幅补图。
"""
    return f"""【图表规则】仅当数据足够且可核验时，用 chart 代码块把数据交给前端绘制；允许0张，无数据用文字或证据表，不写图表占位：
{placement}- 选型：比较大小用 bar；看构成用 donut；看"每天该吃多少"这种区间用 range（逐行写"名称 | 下限 | 上限"，必须写 unit）。
- 行数：任何图至少 2 行数据；只有一组区间或只有一个比较对象时不要画图，改用文字或证据表（单行图在前端无法成图，会退化成代码块）。
- 位置：放在讲数量的小节末尾；每张图后面紧跟一句解读结论（"同样 100 克，差了 10 倍"这种），不能只丢一张图。
- 写法：单独一行三个反引号加 chart，接着逐行写 type / title / unit / basis / source，再逐行写数据，最后三个反引号收尾。
- 字段：title 是"这张图回答什么问题"（不超过 40 字）；source 必填，写数据出处；bar 与 range 必须写 unit。
- 口径：basis 必填，只能写「每100克可食部」「每日」「每份」三选一——比较食物成分用每100克可食部，推荐摄入量用每日，一餐/一份食物用每份。没有口径的数字不许出现：35 是每 100 克还是每一份，读者判断不了。
- 数据必须来自本次提供且可追溯的来源，机构名称不能代替记录。比例图也须有可核对的分子、分母及同一口径；缺数据就不画，禁止估算或编造比例。推荐区间、回归转折点、置信区间不是同一种统计量，不得直接作同类数值比较。"""


# ===== 板块归属检查 =====
# 母稿用【#标签#】分区，图表放错区就等于放给了错误的篇幅
_SECTION_SPANS = [
    ("COMMON", "【#COMMON_BEGIN#】", "【#COMMON_END#】"),
    ("DEEP_PLUS", "【#DEEP_PLUS_BEGIN#】", "【#DEEP_PLUS_END#】"),
    ("DEBATE", "【#DEBATE_ZONE_BEGIN#】", "【#DEBATE_ZONE_END#】"),
]


def chart_placement(text: str) -> Dict[str, int]:
    """统计各板块内的图表数量。没有标签的纯正文返回空 dict"""
    out: Dict[str, int] = {}
    for name, begin, end in _SECTION_SPANS:
        i, j = text.find(begin), text.find(end)
        if i == -1 or j == -1 or j <= i:
            continue
        out[name] = len(CHART_FENCE.findall(text[i:j]))
    return out


def check_placement(text: str) -> List[str]:
    """图表板块归属检查：COMMON 有图 = 速读卡多出了图表"""
    spans = chart_placement(text)
    if not spans:
        return []
    problems: List[str] = []
    if spans.get("COMMON"):
        problems.append(
            f"共识基础内容区有 {spans['COMMON']} 张图表——这段三篇共用，速读卡会跟着出现图表；"
            "请移到深度拓展或学术争议板块"
        )
    return problems

