"""逐条论断 → 来源 → 原文片段的机械绑定，以及三档数值一致性校验。

边界（必须保留）
----------------
1. 本模块只判断"能不能在本次检索证据里找到支撑该句的原文数字/结论词"，
   并在同一句层面检查被引原文是否表面提及论断的实体/对象/人群/口径，
   **不判断临床真伪、不判断语义蕴含是否充分**。整句层是确定性词面对齐
   （`model_calls=0`），`supported_surface` 不等于"这句话在医学上成立"。
2. 绑定成功不等于审核通过。`clinical_review_complete` 永远为 False，
   `automatic_publication_allowed` 永远为 False；AI 预审只能产出待人工确认的条目。
3. 分级政策在这里二次生效：参考文献解析出的来源等级不是 A/B 时，
   即使正文引用了它，也判 `reference_tier_not_public_citation` 失败。
4. 缺失引用（句子里有需要证据的论断但没有任何 [n]）只进入人工审核清单，
   不冒充"已核实"，也不自动放行。

机器可判失败的错误码
--------------------
- reference_identity_unverifiable      参考文献既无 PMID/DOI，标题也无法对齐证据
- reference_source_not_in_evidence     参考文献有 PMID/DOI，但本次检索证据里没有这条来源
- reference_tier_not_public_citation   来源等级低于对外引用要求（C/D/U）
- claim_reference_number_missing       正文引用了 [n]，参考文献列表里没有 n
- claim_value_not_in_source            引用来源里找不到该句的数字（含区间端点）
- claim_conclusion_not_in_source       引用来源里找不到该句的核心结论词
- claim_measure_basis_mismatch         同一数字在来源里是另一计量口径（总纤维/不溶性纤维、μg RE/RAE）
- claim_frequency_basis_mismatch       来源是时间间隔而正文写成餐次（或反之），数字相同不代表同一频次
- tier_value_contradicts_ledger        某一档（速读/深度/综述）的数值与已绑定核心论断冲突
- tier_direction_conflict              同一数值在两档里的方向性结论相反（“无额外增益” vs “继续增加”）

另有一条"编辑面向"的确定性码（severity=manual_review，不阻断发布但会进逐条审核表）：

- claim_population_scope_not_retained  文章声明的是普通成人，被引来源却是专病人群口径
                                       （成人肥胖/成人糖尿病…），而该句及其所在段落都没
                                       有保留人群范围。词面对齐再高也不能算整句被支持：
                                       "去掉人群的建议仍被原文支持"正是误读的入口。
"""
from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Tuple

from services.article_claims import canonical_unit
from services.article_paragraphs import paragraphs
from services import knowledge_policy

REF_SPLIT = "【#REF_LIST#】"

# 数值 + 单位。单位表只用于识别"这句话在讲一个可核对的量"，不做量纲换算。
UNITS = (
    r"g/kg|g/kg体重|克/公斤|克/千克|g|克|mg|毫克|μg|ug|微克|kg|公斤|"
    r"kcal|千卡|kJ|千焦|IU|ml|毫升|L|升|%|％|次|分钟|小时|天|周|月|岁|人|名|项|篇|倍"
)
# 负号与科学计数必须保留：丢掉负号会把 "-500" 与 "500" 当成同一个值，
# 把 "1.5e3 mg" 读成 "3 mg"。
_NUMBER = r"[+\-]?\d+(?:\.\d+)?(?:[eE][+\-]?\d+)?"
_RANGE = re.compile(
    rf"(?<![\d.])({_NUMBER})\s*[-–—~～至]\s*({_NUMBER})\s*(?:{UNITS})", re.I
)
_NUM = re.compile(rf"(?<![\d.])({_NUMBER})\s*(?:{UNITS})", re.I)
_PERCENT = re.compile(rf"(?<![\d.])({_NUMBER})\s*[%％]")
# 角标括号允许全角/方头：模型偶尔输出 【1】［1］，语义与 [1] 相同。
_CITE = re.compile(r"[\[［【]\s*(\d{1,3})\s*[\]］】]")
_SENTENCE = re.compile(r"[^。！？；;\n]+(?:[。！？；;]|$)")

_CONCLUSION_VERBS = re.compile(
    r"显示|表明|发现|证明|证实|说明|提示|研究|试验|Meta|荟萃|系统综述|系统评价|立场声明|"
    r"指南|队列|随机对照|相关|增加|降低|提高|减少|导致|风险|有效|效果|结论|证据|获益|更明显|维持",
    re.I,
)
_LIMIT_MARKERS = re.compile(
    # "范围/区间"是数值本身的形态名词（如"参考范围1.4–2.0"），不代表保留了适用人群或前提；
    # 把它们算作限定会让"短版只留数值名、去掉人群"的句子静默通过。
    r"群体|总体|平均|非个人|个体差异|不适用|不能|不代表|并不意味着|上限|下限|仅|估计"
)
_NEGATED_GAIN = re.compile(
    r"(?:未|没有|并无|不再|不会|不能|无)\s*(?:带来|产生|获得)?\s*(?:额外|进一步|更多)?\s*(?:的)?\s*(?:增益|收益|增加|增长)"
)
_POSITIVE_GAIN = re.compile(
    r"(?:仍|依然|继续|进一步|持续|会|可)\s*(?:带来|产生|获得)?\s*(?:额外|进一步|更多)?\s*(?:的)?\s*(?:增益|收益|增加|增长)"
)


# ---------------------------------------------------------------- 文本归一化

def normalized(text: Any) -> str:
    value = unicodedata.normalize("NFKC", str(text or ""))
    value = value.translate(str.maketrans({"–": "-", "—": "-", "−": "-", "～": "~"}))
    return re.sub(r"\s+", " ", value).strip().casefold()


def _canon_number(raw: Any) -> str:
    try:
        number = float(str(raw).replace(",", ""))
    except (TypeError, ValueError):
        return str(raw)
    if not math.isfinite(number):
        return str(raw)
    text = f"{number:.10f}".rstrip("0").rstrip(".")
    return text or "0"


def _numbers(text: str) -> List[Tuple[str, str]]:
    """返回 [(规范数字, 单位)]，区间拆成两个端点。"""
    found: List[Tuple[str, str]] = []
    consumed: List[Tuple[int, int]] = []
    for match in _RANGE.finditer(text or ""):
        unit = re.sub(r"^[\s\-–—~～至]*", "", match.group(0)[match.end(2) - match.start():]).strip()
        for raw in (match.group(1), match.group(2)):
            found.append((_canon_number(raw), canonical_unit(unit)))
        consumed.append((match.start(), match.end()))
    for match in _NUM.finditer(text or ""):
        if any(start <= match.start() < end for start, end in consumed):
            continue
        unit = match.group(0)[match.end(1) - match.start():].strip()
        found.append((_canon_number(match.group(1)), canonical_unit(unit)))
    for match in _PERCENT.finditer(text or ""):
        if any(start <= match.start() < end for start, end in consumed):
            continue
        found.append((_canon_number(match.group(1)), "%"))
    return list(dict.fromkeys(found))


_OCR_GLUED_RE = re.compile(r"(?<![\d.,])(\d{6,})(?![\d.])")
_OCR_ZERO_RE = re.compile(r"(?<![0-9A-Za-z.,])0\d{1,2}(?![\d.])")


def _source_glued_runs(text: str) -> List[str]:
    """OCR 会把表格里的多个数字连成一串（如 99 / 119 / 100 → "99119100"）。

    这类连写无法确定性还原成单个数值，也不能整体当成一个数参与核对：
    长度 ≥6 位、不在 PMID/标准号等前缀之后、不是年份，才算连写。
    5 位以内的数字（如 15000 mg）仍按正常数值处理。
    """
    runs = []
    for match in _OCR_GLUED_RE.finditer(text or ""):
        token = match.group(1)
        if re.fullmatch(r"(?:19|20)\d{2}", token):
            continue
        prefix = str(text or "")[max(0, match.start() - 16):match.start()]
        if re.search(r"(?:PMID|DOI|GB|GB/T|TCNSS|ISO|WS|NY/T)\s*[:：]?\s*$", prefix, re.I):
            continue
        runs.append(token)
    return runs


def _source_ocr_ambiguous_tokens(text: str) -> List[str]:
    """被 OCR 破坏、无法直接当数值用的原文片段。

    - 连写：99119100（多个数值丢了分隔）；
    - 丢小数点：05 实际是 0.5（中文正文里不会单独写 05）。
    两者都不能直接采信，也不能硬判"来源没有"。
    """
    tokens = list(_source_glued_runs(text))
    tokens.extend(match.group(0) for match in _OCR_ZERO_RE.finditer(text or ""))
    return sorted(set(tokens))


def _ocr_masked_text(text: str) -> str:
    """把 OCR 不可解析的数字改成空格，避免它们以"一个数"的身份进入核对。"""
    value = str(text or "")
    spans = [(match.start(), match.end()) for match in _OCR_GLUED_RE.finditer(value)]
    spans += [(match.start(), match.end()) for match in _OCR_ZERO_RE.finditer(value)]
    for start, end in sorted(spans, reverse=True):
        value = value[:start] + " " * (end - start) + value[end:]
    return value


def _source_numbers(text: str) -> set:
    """来源侧取"全文出现过的所有数字"，不要求单位紧跟。

    为什么不能只取带单位的数字
    --------------------------
    英文摘要写 "49 studies with 1863 participants"，中文正文写 "49项随机对照试验、
    1863名受试者"。单位是中文量词，按单位抽取会让来源侧漏掉 49/1863，
    从而把"来源确实写了"误判成"来源没有"。数字存在性检查只回答"出现过没有"，
    数量级、单位与统计口径仍由人工审核。

    OCR 连写（99119100）和丢小数点（05 表示 0.5）不进入数字集合：它们不是
    "来源里出现过 99119100 或 5 这个值"，而是原值丢了分隔。能否由原文还原
    交给人工，不能在这里默认其一。
    """
    cleaned = _ocr_masked_text(text)
    found = {value for value, _ in _numbers(cleaned)}
    for match in re.finditer(
        r"(?<![\d.])([+\-]?\d{1,3}(?:,\d{3})+|[+\-]?\d+(?:\.\d+)?(?:[eE][+\-]?\d+)?)",
        cleaned,
    ):
        found.add(_canon_number(match.group(1)))
    return found


def _anchors(text: str) -> set:
    """结论句的核对锚点：中文 3-gram + 长度 ≥5 的英文词。"""
    value = normalized(text)
    anchors = set()
    for run in re.findall(r"[\u4e00-\u9fff]{3,}", value):
        for index in range(len(run) - 2):
            tern = run[index:index + 3]
            if tern in ("研究表", "研究显", "这表明", "结果显", "结果表"):
                continue
            anchors.add(tern)
    for word in re.findall(r"[a-z]{5,}", value):
        anchors.add(word)
    return anchors


# 纯数字 needle（已由 _numbers 规范化，如 "30"、"1.4"、"-500"、"1500"）。
_NUMERIC_NEEDLE = re.compile(r"^[+\-]?\d+(?:\.\d+)?(?:[eE][+\-]?\d+)?$")
# 数字 token：前后都不能紧邻数字或小数点，避免 "30" 命中 "3000"、
# "2" 命中 "2.3" 这类子串假阳性。允许千分位与科学计数。
_NUMBER_TOKEN = re.compile(
    r"(?<![\d.,])([+\-]?\d{1,3}(?:,\d{3})+|[+\-]?\d+(?:\.\d+)?(?:[eE][+\-]?\d+)?)(?![\d.])"
)


def _number_token_spans(text: str) -> List[Tuple[int, int, str]]:
    return [
        (match.start(), match.end(), _canon_number(match.group(1)))
        for match in _NUMBER_TOKEN.finditer(text)
    ]


def _needle_positions(text: str, needles: List[str]) -> Dict[str, List[Tuple[int, int]]]:
    """每个 needle 在 text 中的全部出现位置。

    数值 needle 走 token 边界 + 数值相等比较（"2" 能匹配 "2.0"，但不能匹配 "2.3"）；
    非数值 anchor（中文 3-gram、英文词）保持大小写无关的子串匹配。
    """
    spans = None
    low = text.casefold()
    positions: Dict[str, List[Tuple[int, int]]] = {}
    for needle in needles:
        value = str(needle)
        if _NUMERIC_NEEDLE.match(value):
            if spans is None:
                spans = _number_token_spans(text)
            target = _canon_number(value)
            positions[value] = [(start, end) for start, end, canon in spans if canon == target]
            continue
        needle_low = value.casefold()
        hits: List[Tuple[int, int]] = []
        index = low.find(needle_low)
        while index >= 0:
            hits.append((index, index + len(needle_low)))
            index = low.find(needle_low, index + 1)
        positions[value] = hits
    return positions


def _fragment_around(content: str, needles: Iterable[str], width: int = 90) -> str:
    """取能覆盖最多 needle 的原文窗口；一句里有多个数值簇时合并多个窗口。

    为什么要改
    ----------
    旧实现按 needle 顺序取**第一个**子串命中。`30–40 g` 里的 `30` 会先命中
    `700-3000 mg` 中的 `3000`，把睡前酪蛋白句挂到前文的急性剂量句上；而
    `1.4–2.0` + `2.3–3.1` 这种一句两簇的句子，单窗口也只能覆盖第一簇。
    这里改为：数值按 token 边界比较、按覆盖度选窗口、未覆盖的簇追加窗口后用
    ` … ` 显式拼接，让"这是两个不相邻片段"这件事在输出里可见。
    """
    text = re.sub(r"<[^>]+>", " ", str(content or ""))
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    ordered = list(dict.fromkeys(str(item) for item in needles if item))
    if not ordered:
        return text[: width * 2]

    positions = _needle_positions(text, ordered)
    if not any(positions.values()):
        return text[: width * 2]

    covered: set = set()
    windows: List[Tuple[int, int]] = []
    while True:
        uncovered = [needle for needle in ordered if needle not in covered]
        if not uncovered:
            break
        best: Optional[Tuple[Tuple[int, int, int], int, int, set]] = None
        for needle in uncovered:
            for start, end in positions.get(needle, []):
                if any(start <= right and left <= end for left, right in windows):
                    continue  # 该出现位置已被已选窗口吸收
                left = max(0, start - width)
                right = min(len(text), end + width)
                inside = {
                    other for other in uncovered
                    if any(left <= s and e <= right for s, e in positions.get(other, []))
                }
                score = (len(inside), -left, -(right - left))
                if best is None or score > best[0]:
                    best = (score, left, right, inside)
        if best is None:
            break
        _, left, right, inside = best
        windows.append((left, right))
        covered |= inside

    merged: List[Tuple[int, int]] = []
    for left, right in sorted(windows):
        if merged and left <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], right))
        else:
            merged.append((left, right))
    if len(merged) == 1:
        # 单窗口保持原有切片（不额外 strip），避免无关句子的片段哈希被打乱。
        return text[merged[0][0]:merged[0][1]]
    return " … ".join(text[left:right].strip() for left, right in merged)


# ---------------------------------------------------------------- 参考文献

def parse_references(article: str) -> Dict[str, Any]:
    parts = article.split(REF_SPLIT, 1)
    body = parts[1] if len(parts) > 1 else ""
    refs: Dict[str, Dict[str, Any]] = {}
    duplicates: List[str] = []
    for number, text in re.findall(r"^\[(\d+)\]([^\n]*)", body, re.M):
        if number in refs:
            duplicates.append(number)
        pmid = re.search(r"PMID\s*[:：]\s*(\d+)", text, re.I)
        doi = re.search(r"DOI\s*[:：]\s*(10[.]\S+)", text, re.I)
        # 本地来源：LOCAL:<document_id> 是确定性标识，不依赖标题措辞；
        # 页码/定位只从条目里读取，缺失就留空，不从文件名反推。
        local = re.search(r"LOCAL\s*[:：]\s*([^\]\s,;，；]+)", text)
        locator = re.search(r"LOCATOR\s*[:：]\s*(local-[^\s\]]+)", text, re.I)
        page = re.search(r"第\s*(\d+)\s*页", text)
        title = re.split(r"[.。]\s*(?:19|20)\d{2}", text)[0]
        refs[number] = {
            "reference": number,
            "text": text.strip(),
            "pmid": pmid.group(1) if pmid else "",
            "doi": doi.group(1).rstrip(".,;") if doi else "",
            "local_id": local.group(1) if local else "",
            "locator": locator.group(1) if locator else "",
            "page": page.group(1) if page else "",
            "title": title.strip(),
        }
    return {"references": refs, "duplicates": sorted(set(duplicates))}


def _source_meta(record: Dict[str, Any]) -> Dict[str, Any]:
    meta = dict(record)
    if not meta.get("source"):
        meta["source"] = ";".join(
            str(record.get(key) or "")
            for key in ("title", "orig_title", "journal", "source_api", "source_channel", "source_type", "url")
        )
    return meta


def build_source_registry(records: List[Dict[str, Any]], policy=None) -> Dict[str, Any]:
    """把本次检索证据整理成可解析的来源表，并在此处执行分级政策。"""
    by_pmid: Dict[str, Dict[str, Any]] = {}
    by_doi: Dict[str, Dict[str, Any]] = {}
    by_title: Dict[str, Dict[str, Any]] = {}
    by_local: Dict[str, Dict[str, Any]] = {}
    sources: List[Dict[str, Any]] = []
    for record in records or []:
        meta = _source_meta(record)
        pmid = str(record.get("pmid") or "")
        doi = str(record.get("doi") or "")
        title = str(record.get("title") or "")
        collection = str(record.get("_collection") or record.get("collection") or "")
        record_id = str(record.get("card_id") or record.get("id") or pmid or title)
        if pmid or record.get("source_api") or record.get("source_channel"):
            collection = collection or "kb_literature"
        decision = knowledge_policy.resolve_record(
            meta, collection=collection, record_id=record_id, policy=policy
        )
        tier = decision["tier"]
        allowed = list(decision["allowed_usages"])
        source = {
            "source_id": record_id,
            "pmid": pmid,
            "doi": doi,
            "title": title,
            "journal": str(record.get("journal") or ""),
            # 完整摘要优先：knowledge 入库时 abstract_full 未被 800 字展示截断。
            "content": str(record.get("abstract_full") or record.get("content") or ""),
            "content_sha256": hashlib.sha256(
                str(record.get("abstract_full") or record.get("content") or "").encode()
            ).hexdigest(),
            "abstract_completeness": record.get("abstract_completeness") or {},
            "tier": tier,
            "tier_label": _tier_label(tier, policy),
            "allowed_usages": allowed,
            "public_citation_allowed": "public_citation" in allowed,
            "numeric_basis_allowed": "numeric_basis" in allowed,
            "tier_rule": decision.get("rule"),
            # 本地来源溯源：从检索卡片一路带到论断绑定与公开证据。
            "document_id": str(record.get("document_id") or record.get("documentId") or ""),
            "source_file": str(record.get("source_file") or record.get("original_file") or ""),
            "locator": str(record.get("locator") or ""),
            "page": str(record.get("page") or ""),
            "numbers": [],  # 延迟计算，避免对未解析的卡片做无用功
        }
        sources.append(source)
        if pmid:
            by_pmid.setdefault(pmid, source)
        if doi:
            by_doi.setdefault(doi.casefold(), source)
        if title:
            by_title.setdefault(normalized(title), source)
        for key in (source["document_id"], record_id):
            if key:
                by_local.setdefault(str(key), source)
    return {"sources": sources, "by_pmid": by_pmid, "by_doi": by_doi,
            "by_title": by_title, "by_local": by_local}


def _tier_label(tier: str, policy=None) -> str:
    try:
        data = policy if policy is not None else knowledge_policy.load_policy()
        return str((data.get("tiers") or {}).get(tier, {}).get("label") or tier)
    except Exception:
        return tier


def resolve_reference(ref: Dict[str, Any], registry: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str]:
    """返回 (来源, 失败原因)。失败原因是机器可判的稳定字符串。"""
    pmid = str(ref.get("pmid") or "")
    doi = str(ref.get("doi") or "")
    local_id = str(ref.get("local_id") or "")
    title = normalized(ref.get("title"))
    if local_id:
        source = registry["by_local"].get(local_id)
        if not source:
            return None, "reference_source_not_in_evidence"
        return source, ""
    if pmid:
        source = registry["by_pmid"].get(pmid)
        if not source:
            return None, "reference_source_not_in_evidence"
        return source, ""
    if doi:
        source = registry["by_doi"].get(doi.casefold())
        if not source:
            return None, "reference_source_not_in_evidence"
        return source, ""
    if len(title) >= 12:
        source = registry["by_title"].get(title)
        if source:
            return source, ""
        for candidate_title, candidate in registry["by_title"].items():
            if len(candidate_title) >= 12 and (candidate_title in title or title in candidate_title):
                return candidate, ""
    return None, "reference_identity_unverifiable"


# ---------------------------------------------------------------- 论断提取

def _evidence_need(text: str) -> Optional[str]:
    """只把"可核对的量"和"有结论动词的断言"算作需要证据。

    安全边界句（必须由医生评估、不适用于孕妇）不在此列：它们不给事实结论，
    要求给这类句子配文献引用只会制造噪音，反而淹没真正需要核对的地方。
    """
    if _numbers(text):
        return "numeric"
    if _CONCLUSION_VERBS.search(text):
        return "conclusion"
    return None


def _iter_sentences(article: str, node: Dict[str, Any]):
    for match in _SENTENCE.finditer(node["text"]):
        raw = match.group(0)
        left = len(raw) - len(raw.lstrip())
        right = len(raw.rstrip())
        if right <= left:
            continue
        value = article[node["start"] + match.start() + left: node["start"] + match.start() + right]
        if not value.strip():
            continue
        yield {
            "text": value,
            "article_start": node["start"] + match.start() + left,
            "article_end": node["start"] + match.start() + right,
            "paragraph_id": node["paragraph_id"],
            "section": node["section"],
            "view_membership": list(node.get("view_membership") or []),
            "is_summary": bool(node.get("is_summary")),
        }


def _source_number_cache(source: Dict[str, Any]) -> set:
    if not source.get("numbers"):
        source["numbers"] = _source_numbers(source.get("content") or "")
    return source["numbers"]


def _supported_by_anchors(sentence: str, source: Dict[str, Any]) -> Tuple[Optional[bool], int, List[str]]:
    """同语言才做词面核对；跨语言返回 None，交给人工，不冒充"已核实"。

    英文摘要写 "training experience increases the efficacy"，中文正文写
    "训练有素者效果更大"——字符级锚点不可能重叠。此时机器无法证明"来源没有"，
    也不能说"来源有"，只能标成必须人工核对的条目。
    """
    content = str(source.get("content") or "")
    if bool(re.search(r"[\u4e00-\u9fff]", sentence)) != bool(re.search(r"[\u4e00-\u9fff]", content)):
        return None, 0, []
    anchors = _anchors(sentence)
    if not anchors:
        return True, 0, []
    if "anchor_terms" not in source:
        source["anchor_terms"] = _anchors(content)
    shared = sorted(anchors & source["anchor_terms"])
    required = 2 if len(anchors) >= 4 else 1
    return len(shared) >= required, len(shared), shared


# ---------------------------------------------------------------- 整句表面支持
#
# 这一层只回答："被引来源的同一句/相邻句里，除了数字之外，是否也出现了论断的
# 实体、对象、人群、时间、计量基准、频次、因果方向和建议强度"。
# 它不做蕴含推理、不做医学判断、不调用模型；判定不了就显式输出
# undetermined / not_evaluated，不给一个看起来中性的分数。
# 数值命中不再被当成整句支持：数字对但句子对不上，会落到 insufficient。

_SUPPORT_METHOD = "deterministic_lexical_alignment_v2"
_SUPPORT_SUPPORTED = 0.70
_SUPPORT_UNDETERMINED = 0.30

_SUPPORT_STOP_BIGRAMS = {
    "研究", "显示", "表明", "结果", "发现", "证实", "证明", "说明", "提示",
    "本文", "该文", "作者", "我们", "可以", "可能", "需要", "对于", "以及",
    "同时", "此外", "因此", "所以", "但是", "然而", "并且", "而且",
}
_SUPPORT_STOP_WORDS = {
    "that", "with", "from", "this", "these", "those", "were", "have", "been",
    "also", "which", "their", "than", "into", "such", "more", "most", "less",
    "when", "they", "there", "study", "studies", "result", "results", "showed",
    "shows", "found", "using", "used", "however", "therefore", "among",
}

_UNIT_WORDS = re.compile(
    r"(?:g|mg|μg|ug|kg|kcal|kJ|IU|ml|mL|L|克|毫克|微克|公斤|千卡|千焦|毫升|升|"
    r"次|分钟|小时|天|周|个月|月|年|岁|人|名|项|篇|倍|%|％)", re.I)
_NUMBER_MASK = re.compile(r"(?<![\d.])[+\-]?\d+(?:\.\d+)?(?:[eE][+\-]?\d+)?(?![\d.])")

# 同一"计量组"里互斥的口径；数字对得上、口径不同，正是最容易冒充支持的形态。
_MEASURE_BASIS_TERMS = {
    "total_fiber": re.compile(r"总膳食纤维|总纤维|total\s+fib(?:er|re)", re.I),
    "insoluble_fiber": re.compile(r"不溶性膳食纤维|不溶性纤维|insoluble\s+fib(?:er|re)", re.I),
    "soluble_fiber": re.compile(r"可溶性膳食纤维|可溶性纤维|soluble\s+fib(?:er|re)", re.I),
    "vitamin_a_rae": re.compile(r"\bRAE\b|视黄醇活性当量", re.I),
    "vitamin_a_re": re.compile(r"\bRE\b|视黄醇当量", re.I),
}
_MEASURE_BASIS_GROUPS = {
    "dietary_fiber": ("total_fiber", "insoluble_fiber", "soluble_fiber"),
    "vitamin_a": ("vitamin_a_rae", "vitamin_a_re"),
}

_OBJECT_GROUPS = {
    "total_protein": ("总蛋白", "蛋白质总量", "total protein"),
    "whey": ("乳清蛋白", "whey"),
    "casein": ("酪蛋白", "casein"),
    "soy": ("大豆蛋白", "soy protein"),
    "collagen": ("胶原蛋白", "collagen"),
}

_POPULATION_GROUPS = {
    "older_adults": ("老年人", "65岁以上", "older adult", "elderly"),
    "pregnancy": ("孕妇", "妊娠", "孕期", "pregnan"),
    "children": ("儿童", "青少年", "婴幼儿", "child", "adolescen", "pediatric"),
    "kidney_disease": ("肾病", "慢性肾脏病", "肾功能不全", "kidney disease", "renal"),
    "diabetes": ("糖尿病", "diabet"),
    "healthy_adults": ("健康成人", "健康成年人", "healthy adult"),
    "resistance_training": ("阻力训练", "力量训练", "健身", "训练人群", "训练者",
                            "运动人群", "resistance train", "athlet", "exercis"),
    "weight_loss": ("减脂", "减重", "热量限制", "能量限制", "energy restrict",
                    "weight loss", "caloric restrict"),
}

# ---------------------------------------------------------------- 人群范围
#
# 已有一层只能在"论断自己写了人群、来源写了另一人群"时判不一致（population 维度）。
# 真正漏掉的是另一种形态：论断**没写人群**（默认人人适用），而被引来源是专病人群
# 口径（成人肥胖食养指南、成人糖尿病食养指南）。数字与词面全都对得上，
# `supported_surface` 因此给出"看起来被支持"，但把人群删掉这件事没有任何检查。
# 这里补的正是这一条，判定依据全部来自确定性字段：
#   - 文章声明人群：【#META#】人群标签（生成时落盘，不再二次推断）；
#   - 来源人群范围：标题/期刊/文件名这类"这份材料写给谁"的文档级字段；
#   - 范围是否保留：该句及其所在段落里是否还留着人群或适用范围的字样。
# 不扫来源正文：正文里出现"糖尿病患者"经常是对比对象或适用条件说明，
# 用它判族会把普通指南也标成专病口径。
_SCOPE_RETAINED = re.compile(
    r"人群|患者|适用|覆盖|普通成人|成年人|所有人|大众|特殊人群|减重者|消瘦")

_META_AUDIENCE = re.compile(r"人群标签\s*[:：]\s*([^\n]*)")


def _family_of_population_text(text: Any) -> str:
    """人群族判定复用 `article_audience_scope` 的唯一词表，避免两份词表各说各话。"""
    if not str(text or "").strip():
        return ""
    try:
        from services.article_audience_scope import _family_of_group
    except Exception:
        return ""
    return _family_of_group(str(text))


def _document_population_family(source: Dict[str, Any]) -> str:
    """来源（文档级）的人群族。标题没写人群的材料按通用处理。"""
    text = " ".join(str(source.get(key) or "")
                    for key in ("title", "journal", "source_file"))
    return _family_of_population_text(text)


def _article_audience_family(article: str) -> str:
    match = _META_AUDIENCE.search(str(article or ""))
    return _family_of_population_text(match.group(1)) if match else ""


def _scope_retained(text: Any) -> bool:
    if _SCOPE_RETAINED.search(normalized(text)):
        return True
    return bool(_population_groups(str(text or "")))


def _population_scope_issue(sentence: str, source: Dict[str, Any],
                            paragraph_text: str, audience_family: str) -> Optional[Dict[str, Any]]:
    """文章声明普通成人，却被某专病人群来源支撑，且句/段都没保留人群范围。"""
    if audience_family != "general":
        return None
    source_family = _document_population_family(source)
    if source_family in ("", "general"):
        return None
    if _scope_retained(sentence) or _scope_retained(paragraph_text):
        return None
    return {
        "code": "claim_population_scope_not_retained",
        "severity": "manual_review",
        "detail": {
            "audience_family": "general",
            "source_population_family": source_family,
            "source_document": str(source.get("title") or source.get("source_file") or ""),
            "reason": "文章声明普通成人，被引来源是该专病人群口径，但该句和所在段落都没有"
                      "保留人群与前提；词面一致不等于可迁移到所有人，需补人群边界或改写",
        },
    }


# ---------------------------------------------------------------- 跨页表定位
#
# 11-22 基线的 [7] 就是这一形态：chunk 的 locator 写 `#p8`，正文却是**物理 7 页
# 表3 + 物理 8 页续表**拼在一起的。即食谷物/面包/饼干在拼接口之前，糕点之后。
# 一句"四类均≥3g/100g"配上单个页锚点，人工回原文时只能核到其中一半。
# 这属于"锚点不足以定位"，不是"数值找不到"：数值全都在 chunk 里，
# 所以数值核对与整句对齐都不会报，必须单独判一条。
_CONTINUATION = re.compile(r"续表|表\s*\d+[^。；\n]{0,16}续")
_ENUM_TAIL = re.compile(r"[，。；,;（(]|等|均|都|各|一律|为|是|应|需|要")


def _enumerated_items(sentence: str) -> List[str]:
    """取顿号枚举出来的短语（"即食谷物、面包、饼干、糕点"）。

    只在 ≥3 项时才返回：两项枚举更可能是"谷薯类、蔬菜"这种概括并列，
    不足以说明"跨页表把同一句的条目劈成两半"。
    """
    text = _CITE.sub("", str(sentence or ""))
    parts = text.split("、")
    if len(parts) < 3:
        return []
    items: List[str] = []
    for index, part in enumerate(parts):
        seg = part
        if index == 0:
            # 首段带上小标题/引导语（"（四）看标签：例如即食谷物"），只留最后一段
            seg = re.split(r"[：:]|例如|比如|诸如|如", seg)[-1]
        seg = _ENUM_TAIL.split(seg)[0].strip(" *")
        if 2 <= len(seg) <= 8:
            items.append(seg)
    return items


def _source_page_span_issue(sentence: str, source: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """断言的枚举项被来源的跨页表拼接口分开：单页 locator 钉不住整句。"""
    content = str(source.get("content") or "")
    marker = _CONTINUATION.search(content)
    if not content or marker is None:
        return None
    items = _enumerated_items(sentence)
    if len(items) < 3:
        return None
    head, tail = content[:marker.start()], content[marker.end():]
    before = {item for item in items if item in head}
    after = {item for item in items if item in tail}
    split = sorted((before - after) | (after - before))
    if not (before - after) or not (after - before):
        return None
    return {
        "code": "claim_source_page_span_not_unique",
        "severity": "manual_review",
        "detail": {
            "items_before_break": sorted(before - after),
            "items_after_break": sorted(after - before),
            "split_items": split,
            "locator": str(source.get("locator") or ""),
            "reason": "该句枚举的条目被被引 chunk 的跨页表拼接口分开，"
                      "现有单页 locator 无法同时定位全部条目；需按物理页拆锚点",
        },
    }


_FREQ_INTERVAL = re.compile(
    r"每\s*(\d+(?:\.\d+)?)\s*[-–—~～至]\s*(\d+(?:\.\d+)?)\s*(?:个)?(?:小时|h\b)", re.I)
_FREQ_MEALS = re.compile(
    r"(\d+(?:\.\d+)?)\s*[-–—~～至]\s*(\d+(?:\.\d+)?)\s*(?:餐|顿|次正餐|meals?)", re.I)
_TIME_WINDOW = re.compile(r"(\d+(?:\.\d+)?)\s*(天|日|周|星期|个月|月|年)")
_VERSION_PATTERN = re.compile(r"(20\d{2})\s*(?:年版|版)")

_CAUSAL_CLAIM = re.compile(r"导致|造成|引发|引起|使得|致使|决定了|治愈|预防|消除")
_CAUSAL_SOURCE = re.compile(
    r"导致|造成|引发|引起|使得|致使|增加|降低|提高|减少|改善|"
    r"cause|lead to|result in|induce|increase|decrease|reduce|improve", re.I)
_ASSOCIATION_SOURCE = re.compile(
    r"相关|有关|关联|伴随|associated|correlated|linked|relationship", re.I)

_STRONG_RECOMMENDATION = re.compile(r"必须|务必|一定要|应当|建议所有|建议每人|每日至少|绝对")
_WEAK_RECOMMENDATION = re.compile(
    r"可以考虑|可酌情|视情况|如有需要|可以选择|may\b|might\b|optional|consider", re.I)

_QUALIFIER_TERMS = (
    "健康成人", "健康成年人", "受试者", "训练人群", "训练者", "老年人", "孕妇",
    "儿童", "情况下", "前提下", "通常", "一般", "可能", "或许", "建议", "仅",
    "只", "部分人", "短期", "长期",
)
_UNIVERSAL_TERMS = ("所有", "任何", "人人", "一律", "必然", "一定", "完全",
                    "绝对", "都能", "均可", "无一例外")

_HEADCOUNT_UNITS = {"人", "名"}
_HEADCOUNT_NOUN = re.compile(
    r"人|名|位|受试者|参与者|患者|儿童|成人|participants?|subjects?|patients?|adults?|children",
    re.I)
_MEASURE_UNIT_AFTER = re.compile(
    r"^\s*(?:kcal|千卡|kJ|千焦|g|克|mg|毫克|μg|微克|%|％|kg|公斤|ml|毫升|IU)", re.I)

_SOURCE_SENTENCE = re.compile(r"[^。！？；;!?\n]+[。！？；;!?]?")


def _content_anchors(text: Any) -> set:
    """去掉引用角标、数字与单位后的 2-gram / 英文词，用于词面对齐。

    只保留"论断讲了什么"的字符，避免数字命中被误当成整句支持。
    """
    value = _CITE.sub(" ", normalized(text))
    value = _NUMBER_MASK.sub(" ", value)
    value = _UNIT_WORDS.sub(" ", value)
    anchors = set()
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", value):
        for index in range(len(run) - 1):
            gram = run[index:index + 2]
            if gram not in _SUPPORT_STOP_BIGRAMS:
                anchors.add(gram)
    for word in re.findall(r"[a-z]{4,}", value):
        if word not in _SUPPORT_STOP_WORDS:
            anchors.add(word)
    return anchors


def _source_sentences(content: str) -> List[str]:
    text = re.sub(r"<[^>]+>", " ", str(content or ""))
    text = re.sub(r"\s+", " ", text).strip()
    pieces = [match.group(0).strip() for match in _SOURCE_SENTENCE.finditer(text)]
    pieces = [piece for piece in pieces if len(piece) >= 6]
    return pieces or ([text] if text else [])


def _best_source_sentence(sentence: str, source: Dict[str, Any]) -> Dict[str, Any]:
    """返回与论断词面重叠最高的那一句来源原文（deterministic，同输入同输出）。"""
    claim = _content_anchors(sentence)
    best: Dict[str, Any] = {"sentence": "", "alignment": 0.0, "shared": []}
    if not claim:
        return best
    for piece in _source_sentences(str(source.get("content") or "")):
        shared = claim & _content_anchors(piece)
        alignment = len(shared) / len(claim)
        if alignment > best["alignment"]:
            best = {"sentence": piece, "alignment": round(alignment, 4),
                    "shared": sorted(shared)}
    return best


def _basis_groups(text: str) -> Dict[str, List[str]]:
    found = {name for name, pattern in _MEASURE_BASIS_TERMS.items()
             if pattern.search(str(text or ""))}
    groups: Dict[str, List[str]] = {}
    for group, members in _MEASURE_BASIS_GROUPS.items():
        hit = sorted(found & set(members))
        if hit:
            groups[group] = hit
    return groups


def _population_groups(text: str) -> set:
    value = normalized(text)
    return {group for group, terms in _POPULATION_GROUPS.items()
            if any(term in value for term in terms)}


def _object_groups(text: str) -> set:
    value = normalized(text)
    return {group for group, terms in _OBJECT_GROUPS.items()
            if any(term in value for term in terms)}


def _mean_to_headcount_issue(sentence: str, source_content: str,
                             numbers: List[Tuple[str, str]]) -> Optional[Dict[str, Any]]:
    """来源里的同一数字是"平均量"而不是"人数"时，把人数推断标出来。

    只在论断明确用了 人/名 计数、且来源中该数字的所有出现都没有人数语境时触发；
    这是误判成本较低的一条（仍进人工清单，不直接判硬失败）。
    """
    headcount_values = [value for value, unit in numbers if unit in _HEADCOUNT_UNITS]
    if not headcount_values:
        return None
    spans = _number_token_spans(str(source_content or ""))
    suspicious = []
    for value in headcount_values:
        hits = [(start, end) for start, end, canon in spans if canon == _canon_number(value)]
        if not hits:
            continue
        if any(_HEADCOUNT_NOUN.search(str(source_content)[end:end + 12]) for _, end in hits):
            continue
        if any(_MEASURE_UNIT_AFTER.match(str(source_content)[end:end + 8]) for _, end in hits):
            suspicious.append(value)
    if not suspicious:
        return None
    return {
        "code": "claim_mean_to_headcount_inference",
        "severity": "manual_review",
        "detail": {
            "values": suspicious,
            "reason": "该数字在来源中只以平均量/测量值出现，没有人数语境；"
                      "把平均值当人数属于口径越界，需回原文核对",
        },
    }


def _dimension_report(sentence: str, source: Dict[str, Any],
                      best_sentence: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """逐条绑定对象/人群/时间/版本/计量基准/频次/因果/建议强度。

    返回 (dimensions, issues)。dimensions 的 status 取值：
    consistent / conflict / unsupported / unknown / not_asserted。
    只有 conflict 会让整句支持判成 contradicted；unsupported 只让整句判成
    insufficient（有词面重叠但该维度没被来源支持）。
    """
    content = str(source.get("content") or "")
    title = str(source.get("title") or "")
    value = normalized(sentence)
    evidence_sentence = best_sentence or content
    evidence_value = normalized(evidence_sentence)
    dimensions: Dict[str, Any] = {}
    issues: List[Dict[str, Any]] = []

    def record(name: str, status: str, detail: Optional[Dict[str, Any]] = None) -> None:
        dimensions[name] = {"status": status}
        if detail:
            dimensions[name]["detail"] = detail

    # 对象
    claim_objects = _object_groups(sentence)
    source_objects = _object_groups(content)
    if not claim_objects:
        record("object", "not_asserted")
    elif claim_objects & source_objects:
        record("object", "consistent", {"claim": sorted(claim_objects),
                                        "source": sorted(claim_objects & source_objects)})
    elif source_objects:
        record("object", "unsupported", {"claim": sorted(claim_objects),
                                         "source": sorted(source_objects)})
        issues.append({
            "code": "claim_object_mismatch", "severity": "manual_review",
            "detail": {"claim_object": sorted(claim_objects),
                       "source_object": sorted(source_objects),
                       "reason": "论断讨论的对象与来源讨论的对象不同；数字相同也不构成支持"},
        })
    else:
        record("object", "unknown")

    # 人群
    claim_population = _population_groups(sentence)
    source_population = _population_groups(content)
    if not claim_population:
        record("population", "not_asserted")
    elif any(term in normalized(content) for group in claim_population
             for term in _POPULATION_GROUPS[group]):
        record("population", "consistent", {"claim": sorted(claim_population)})
    elif source_population:
        record("population", "unsupported", {"claim": sorted(claim_population),
                                             "source": sorted(source_population)})
        issues.append({
            "code": "claim_population_mismatch", "severity": "manual_review",
            "detail": {"claim_population": sorted(claim_population),
                       "source_population": sorted(source_population),
                       "reason": "论断适用人群在来源全文中没有出现，来源明确讨论的是另一人群"},
        })
    else:
        record("population", "unknown")

    # 计量基准（总纤维/不溶性纤维、μg RE/RAE 等互斥口径）
    claim_basis = _basis_groups(sentence)
    source_basis = _basis_groups(content)
    basis_status = "not_asserted"
    for group, members in claim_basis.items():
        if source_basis.get(group):
            if set(members) & set(source_basis[group]):
                basis_status = "consistent"
            else:
                basis_status = "conflict"
                issues.append({
                    "code": "claim_measure_basis_mismatch", "severity": "hard_fail",
                    "detail": {"claim_basis": members, "source_basis": source_basis[group],
                               "reason": "同一数字对应的是另一计量口径（如总纤维 vs 不溶性纤维、"
                                         "μg RE vs RAE）；数值命中不能跨口径采信"},
                })
                break
        else:
            basis_status = "unsupported" if basis_status in ("not_asserted", "consistent") \
                else basis_status
            issues.append({
                "code": "claim_measure_basis_unstated", "severity": "manual_review",
                "detail": {"claim_basis": members,
                           "reason": "来源没有写明该数值的计量口径，无法证明是同一基准"},
            })
    record("measure_basis", basis_status,
           {"claim": claim_basis, "source": source_basis} if claim_basis else None)

    # 频次（每 3–4 小时 vs 3–4 餐）
    claim_interval = _FREQ_INTERVAL.findall(value)
    claim_meals = _FREQ_MEALS.findall(value)
    source_interval = _FREQ_INTERVAL.findall(normalized(content))
    source_meals = _FREQ_MEALS.findall(normalized(content))
    if claim_interval and source_meals and not source_interval:
        record("frequency", "conflict", {"claim": "interval", "source": "meals"})
        issues.append({
            "code": "claim_frequency_basis_mismatch", "severity": "hard_fail",
            "detail": {"claim_frequency": "每3–4小时", "source_frequency": "3–4餐",
                       "reason": "来源给的是进食次数，论断改成了时间间隔（或反之）；"
                                 "数字相同不代表同一频次口径"},
        })
    elif claim_meals and source_interval and not source_meals:
        record("frequency", "conflict", {"claim": "meals", "source": "interval"})
        issues.append({
            "code": "claim_frequency_basis_mismatch", "severity": "hard_fail",
            "detail": {"claim_frequency": "餐次", "source_frequency": "小时间隔",
                       "reason": "来源给的是时间间隔，论断改成了餐次；数字相同不代表同一频次口径"},
        })
    elif claim_interval or claim_meals:
        record("frequency", "consistent" if (claim_interval and source_interval)
               or (claim_meals and source_meals) else "unknown")
    else:
        record("frequency", "not_asserted")

    # 时间窗
    claim_windows = {f"{number}{unit}" for number, unit in _TIME_WINDOW.findall(value)}
    source_windows = {f"{number}{unit}" for number, unit in _TIME_WINDOW.findall(normalized(content))}
    if not claim_windows:
        record("time_window", "not_asserted")
    elif claim_windows & source_windows:
        record("time_window", "consistent", {"claim": sorted(claim_windows)})
    elif source_windows:
        record("time_window", "unsupported", {"claim": sorted(claim_windows),
                                              "source": sorted(source_windows)})
        issues.append({
            "code": "claim_time_window_mismatch", "severity": "manual_review",
            "detail": {"claim_window": sorted(claim_windows),
                       "source_window": sorted(source_windows),
                       "reason": "论断的时间窗与来源不同；同数字出现在另一时间窗不算支持"},
        })
    else:
        record("time_window", "unknown")

    # 来源版本
    claim_versions = set(_VERSION_PATTERN.findall(normalized(sentence)))
    source_versions = set(_VERSION_PATTERN.findall(normalized(content + " " + title)))
    if not claim_versions:
        record("source_version", "not_asserted")
    elif claim_versions & source_versions:
        record("source_version", "consistent", {"version": sorted(claim_versions)})
    elif source_versions:
        record("source_version", "unsupported", {"claim": sorted(claim_versions),
                                                 "source": sorted(source_versions)})
        issues.append({
            "code": "claim_source_version_mismatch", "severity": "manual_review",
            "detail": {"claim_version": sorted(claim_versions),
                       "source_version": sorted(source_versions),
                       "reason": "论断引用的是另一版指南/标准，却被挂到了本版来源上"},
        })
    else:
        record("source_version", "unknown")

    # 因果 vs 相关
    if _CAUSAL_CLAIM.search(value):
        if _ASSOCIATION_SOURCE.search(evidence_value) and not _CAUSAL_SOURCE.search(evidence_value):
            record("causality", "unsupported", {"claim": "causal", "source": "association"})
            issues.append({
                "code": "claim_causal_overreach", "severity": "manual_review",
                "detail": {"reason": "来源只报告相关/关联，论断改写成了因果；"
                                     "这是带引用的越界因果"},
            })
        elif _CAUSAL_SOURCE.search(evidence_value) or _CAUSAL_CLAIM.search(evidence_value):
            record("causality", "consistent")
        else:
            record("causality", "unknown")
    else:
        record("causality", "not_asserted")

    # 建议强度
    if _STRONG_RECOMMENDATION.search(value):
        if _WEAK_RECOMMENDATION.search(evidence_value) and not _STRONG_RECOMMENDATION.search(evidence_value):
            record("recommendation_strength", "unsupported",
                   {"claim": "strong", "source": "weak"})
            issues.append({
                "code": "claim_recommendation_strength_overreach", "severity": "manual_review",
                "detail": {"reason": "来源用可选/酌情表述，论断改成了必须/应当"},
            })
        elif _STRONG_RECOMMENDATION.search(evidence_value):
            record("recommendation_strength", "consistent")
        else:
            record("recommendation_strength", "unknown")
    else:
        record("recommendation_strength", "not_asserted")

    # 限定语丢失
    universal = [term for term in _UNIVERSAL_TERMS if term in value]
    source_qualifiers = [term for term in _QUALIFIER_TERMS if term in evidence_value]
    if universal and source_qualifiers:
        retained = [term for term in source_qualifiers if term in value]
        if not retained:
            record("qualifier", "unsupported", {"claim": universal,
                                                "source": source_qualifiers})
            issues.append({
                "code": "claim_qualifier_dropped", "severity": "manual_review",
                "detail": {"claim_universal": universal,
                           "source_qualifiers": source_qualifiers,
                           "reason": "来源带适用条件/不确定性，改写成绝对表述时限定被删"},
            })
        else:
            record("qualifier", "consistent", {"retained": retained})
    elif universal:
        record("qualifier", "unknown")
    else:
        record("qualifier", "not_asserted")

    return dimensions, issues


def assess_sentence_support(sentence: str, source: Dict[str, Any],
                            numbers: Optional[List[Tuple[str, str]]] = None, *,
                            paragraph_text: str = "",
                            audience_family: str = "") -> Dict[str, Any]:
    """确定性整句表面支持评估：零模型调用、可复现、判定不了就明说。

    ``paragraph_text`` / ``audience_family`` 只用于人群范围判定（来源是专病人群口径、
    文章声明普通成人时，句/段必须保留人群边界）。缺省空值时不判这一条，
    既有单元测试与单句调用行为不变。
    """
    content = str(source.get("content") or "")
    numbers = numbers or []
    result: Dict[str, Any] = {
        "method": _SUPPORT_METHOD,
        "model_calls": 0,
        "is_semantic_review": False,
        "is_medical_review": False,
        "status": "not_evaluated",
        "numeric_claim": bool(numbers),
        "alignment": None,
        "shared_anchors": [],
        "claim_anchor_count": 0,
        "source_sentence": "",
        "source_sentence_sha256": "",
        "dimensions": {},
        "issues": [],
        "thresholds": {"supported": _SUPPORT_SUPPORTED, "undetermined": _SUPPORT_UNDETERMINED},
    }
    if not content.strip():
        result["issues"].append({
            "code": "claim_sentence_support_not_evaluable", "severity": "manual_review",
            "detail": {"reason": "被引来源没有可读正文，无法做整句核对"},
        })
        return result

    same_language = (bool(re.search(r"[\u4e00-\u9fff]", sentence))
                     == bool(re.search(r"[\u4e00-\u9fff]", content)))
    if not same_language:
        result["issues"].append({
            "code": "claim_sentence_support_cross_language_unchecked",
            "severity": "manual_review",
            "detail": {"reason": "正文与来源语言不同，字符级整句核对不可用；"
                                 "该条保持待人工确认，不视为已支持"},
        })
        return result

    claim_anchors = _content_anchors(sentence)
    result["claim_anchor_count"] = len(claim_anchors)
    headcount_issue = _mean_to_headcount_issue(sentence, content, numbers)
    # 人群范围在同一次判定里只算一遍：词面对齐失败的分支也要带上它，
    # 否则"句子本身就对不上"会掩盖"人群范围也没保留"这条编辑侧问题。
    scope_issue = _population_scope_issue(sentence, source, paragraph_text, audience_family)
    span_issue = _source_page_span_issue(sentence, source)

    def add_scope_issue(status: str) -> None:
        if not scope_issue:
            return
        dimensions = result["dimensions"]
        existing = dimensions.get("population") or {}
        if existing.get("status") in (None, "not_asserted", "unknown"):
            dimensions["population"] = {
                "status": status,
                "detail": {"source_document": scope_issue["detail"]["source_document"]},
            }
        result["issues"].append(scope_issue)

    def add_span_issue() -> None:
        # 跨页定位问题与"整句是否被支持"正交：数值能全命中、对齐也能过，
        # 但单页 locator 仍钉不住整句，必须单独进人工清单。
        if span_issue:
            result["issues"].append(span_issue)

    if not claim_anchors:
        result["issues"].append({
            "code": "claim_sentence_support_not_evaluable", "severity": "manual_review",
            "detail": {"reason": "论断只有数值与单位，没有可对齐的实体词"},
        })
        add_scope_issue("unsupported")
        add_span_issue()
        if headcount_issue:
            result["dimensions"]["headcount"] = {"status": "conflict"}
            result["issues"].append(headcount_issue)
            result["status"] = "contradicted"
        return result

    best = _best_source_sentence(sentence, source)
    result["alignment"] = best["alignment"]
    result["shared_anchors"] = best["shared"][:16]
    if best["sentence"]:
        result["source_sentence"] = best["sentence"][:300]
        result["source_sentence_sha256"] = hashlib.sha256(
            best["sentence"].encode()).hexdigest()

    alignment = float(best["alignment"])
    if alignment < _SUPPORT_UNDETERMINED:
        # 数字对得上、但没有一句来源在讲同一件事：这是"同数字不支持整句"。
        result["status"] = "insufficient"
        result["issues"].append({
            "code": "claim_numbers_only_no_sentence_support" if numbers
                    else "claim_sentence_support_insufficient",
            "severity": "manual_review",
            "detail": {"alignment": alignment,
                       "reason": "来源中找不到与论断实体词重叠的句子；"
                                 "数值命中不能替代整句支持"},
        })
        add_scope_issue("unsupported")
        add_span_issue()
        if headcount_issue:
            result["dimensions"]["headcount"] = {"status": "conflict"}
            result["issues"].append(headcount_issue)
            result["status"] = "contradicted"
        return result

    dimensions, issues = _dimension_report(sentence, source, best["sentence"])
    if headcount_issue:
        dimensions["headcount"] = {"status": "conflict"}
        issues.append(headcount_issue)
    if scope_issue:
        # 维度已由 _dimension_report 算过一遍；这里只补"句子里根本没有人群"那种形态，
        # 不覆盖已有的 conflict / consistent。词面重叠再高，删掉人群也不能算整句被支持。
        existing = dimensions.get("population") or {}
        if existing.get("status") in (None, "not_asserted", "unknown"):
            dimensions["population"] = {
                "status": "unsupported",
                "detail": {"source_document": scope_issue["detail"]["source_document"]},
            }
        issues.append(scope_issue)
    result["dimensions"] = dimensions
    result["issues"].extend(issues)

    contradicted = any(item.get("status") == "conflict" for item in dimensions.values())
    if contradicted:
        result["status"] = "contradicted"
    elif issues:
        # 有具体维度没被来源支持（因果越界、限定丢失、人群/时间/版本不符）：
        # 即便词面重叠很高，也只能判"证据不足"，不能判支持。
        result["status"] = "insufficient"
    elif alignment >= _SUPPORT_SUPPORTED:
        result["status"] = "supported_surface"
    else:
        result["status"] = "undetermined"
        result["issues"].append({
            "code": "claim_sentence_support_undetermined", "severity": "manual_review",
            "detail": {"alignment": alignment,
                       "reason": "词面部分重叠但不足以判定整句被支持，也不足以判矛盾"},
        })
    # 跨页定位问题只进人工清单，不改写整句支持结论：
    # "数值与词面都能对上、只是页锚点不够用"与"整句不被支持"是两件事。
    add_span_issue()
    return result


def _chart_evidence_findings(article: str, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """图表块与被引来源的确定性核对：来源能否定位、数值是否在原文、开闭区间是否被改窄。

    只报 manual_review：图表是内容，脚本没有资格替作者改数；
    但"图上这条区间在原文里是开放上界"这类改窄必须能被机器发现，
    不能只靠人眼（11-22 基线的蔬菜行就是 300～500g（生重）甚至更多 被画成闭区间）。
    """
    findings: List[Dict[str, Any]] = []
    for match in _CHART_BLOCK.finditer(article or ""):
        meta, rows = _chart_rows(match.group(1))
        if not rows:
            continue
        title = meta.get("title", "")
        source_text = str(meta.get("source") or "")
        record = _resolve_chart_source(source_text, records)
        if record is None:
            findings.append({
                "code": "chart_source_unresolved",
                "severity": "manual_review",
                "article_start": match.start(),
                "article_end": match.end(),
                "detail": {"title": title, "source": source_text,
                           "reason": "图表 source 无法对到本次证据里的任何来源；"
                                     "图表数字没有可核对的出处"},
            })
            continue
        content = str(record.get("content") or "")
        missing = sorted({num for _, nums in rows for num in nums if num not in content})
        if missing:
            findings.append({
                "code": "chart_value_not_in_source",
                "severity": "manual_review",
                "article_start": match.start(),
                "article_end": match.end(),
                "detail": {"title": title, "missing_values": missing,
                           "locator": str(record.get("locator") or ""),
                           "reason": "图表行里的数值在被引来源中找不到；图表不能自带未入包的数"},
            })
        sentences = _source_sentences(content)
        for label, nums in rows:
            if not nums:
                continue
            upper = nums[-1]
            sentence = next((item for item in sentences if str(label)[:6] and str(label)[:6] in item), "")
            if not sentence or not _CHART_OPEN_BOUND.search(sentence):
                continue
            if upper not in sentence:
                continue
            findings.append({
                "code": "chart_range_closes_open_bound",
                "severity": "manual_review",
                "article_start": match.start(),
                "article_end": match.end(),
                "detail": {"title": title, "row": label, "chart_upper": upper,
                           "source_sentence": sentence[:160],
                           "locator": str(record.get("locator") or ""),
                           "reason": "来源原文是开放上界（甚至更多/以上/至少），"
                                     "图表却画成有上限的闭区间；改窄了原文条件"},
            })
    return findings


_CHART_BLOCK = re.compile(r"```chart[ \t]*\n(.*?)```", re.S)
_CHART_META = re.compile(r"^(type|title|unit|basis|source|center|note|dataset_id|food_ids|nutrient)\s*[:：]\s*(.*)$", re.I)
_CHART_OPEN_BOUND = re.compile(r"甚至更多|以上|至少|不低于|不小于|不设上限|≥|>=")


def _chart_rows(body: str) -> Tuple[Dict[str, str], List[Tuple[str, List[str]]]]:
    meta: Dict[str, str] = {}
    rows: List[Tuple[str, List[str]]] = []
    for line in str(body or "").splitlines():
        line = line.strip()
        if not line:
            continue
        hit = _CHART_META.match(line)
        if hit:
            meta[hit.group(1).lower()] = hit.group(2).strip()
            continue
        cells = [cell.strip() for cell in re.split(r"\s*[|,，]\s*", line) if cell.strip()]
        if len(cells) >= 2:
            rows.append((cells[0], [cell for cell in cells[1:] if re.search(r"\d", cell)]))
    return meta, rows


def _resolve_chart_source(source_text: str, records: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """把图表 source（"《某指南》第13页"）对到本次证据记录：先标题，再页码消歧。"""
    text = str(source_text or "")
    fallback: Optional[Dict[str, Any]] = None
    for record in records or []:
        title = str(record.get("title") or record.get("source_file") or "").strip()
        if not title or title not in text:
            continue
        page = str(record.get("page") or "").strip()
        if page and (f"{page}页" in text or f"p{page}" in text or f"#p{page}" in text):
            return record
        fallback = fallback or record
    return fallback


def _support_layers(claims: List[Dict[str, Any]],
                    findings: List[Dict[str, Any]]) -> Dict[str, Any]:
    """三层审核视图：格式/定位/数值覆盖、整句表面支持、真人专业审核。"""
    status_counts: Dict[str, int] = {}
    dimension_counts: Dict[str, int] = {}
    rows = []
    for claim in claims:
        assessment = claim.get("support_assessment") or {}
        status = str(assessment.get("status") or "not_evaluated")
        status_counts[status] = status_counts.get(status, 0) + 1
        for name, value in (assessment.get("dimensions") or {}).items():
            key = f"{name}:{(value or {}).get('status')}"
            dimension_counts[key] = dimension_counts.get(key, 0) + 1
        rows.append({
            "claim_id": claim.get("claim_id"),
            "claim_status": claim.get("status"),
            "sentence_support": status,
            "alignment": assessment.get("alignment"),
            "issue_codes": sorted({str(item.get("code")) for item in assessment.get("issues") or []}),
        })
    hard_codes = sorted({item["code"] for item in findings if item["severity"] == "hard_fail"})
    numeric_claims = sum(1 for claim in claims if claim.get("numbers"))
    return {
        "layers": {
            "format_locator_numeric": {
                "description": "引用编号存在、来源存在、来源等级允许对外引用、数值逐字覆盖",
                "claims": len(claims),
                "numeric_claims": numeric_claims,
                "failed_codes": hard_codes,
                "status": "failed" if hard_codes else ("passed" if claims else "not_applicable"),
            },
            "sentence_surface_support": {
                "description": "确定性词面对齐：被引原文是否在同一句里出现论断的实体、对象、"
                               "人群、时间、计量基准、频次、因果与建议强度",
                "method": _SUPPORT_METHOD,
                "model_calls": 0,
                "is_semantic_review": False,
                "is_medical_review": False,
                "thresholds": {"supported": _SUPPORT_SUPPORTED,
                               "undetermined": _SUPPORT_UNDETERMINED},
                "status_counts": dict(sorted(status_counts.items())),
                "dimension_counts": dict(sorted(dimension_counts.items())),
                "claims": rows,
                "not_entailment_note": "词面对齐不是语义蕴含：supported_surface 只表示"
                                       "原文表面提及了这些要素，仍须真人专业审核",
            },
            "human_professional_review": {
                "description": "真人专业审核（临床/营养）",
                "status": "pending",
                "clinical_review_complete": False,
                "required": True,
            },
        },
        "public_summary": {
            "status": "pending_human_review",
            "medical_review_complete": False,
            "deterministic_pass_is_not_medical_pass": True,
            "sentence_support_method": _SUPPORT_METHOD,
            "model_calls": 0,
            "sentence_support_status_counts": dict(sorted(status_counts.items())),
        },
    }


def _claim_id(paragraph_id: str, start: int, code: str = "", discriminator: str = "") -> str:
    # 同一段落/同一位置可能命中不同核心论断。只按 (code, paragraph, start) 生成 ID
    # 会让两条不同问题拿到同一个 item_id，审核时一条结论被静默合并。
    raw = f"{code}\0{paragraph_id}\0{start}\0{discriminator}"
    return "cb-" + hashlib.sha256(raw.encode()).hexdigest()[:16]


# ---------------------------------------------------------------- 主流程

def bind_article_claims(
    article: str,
    records: List[Dict[str, Any]],
    ledger: Optional[Dict[str, Any]] = None,
    policy=None,
    *,
    scope_version: str = "v1",
) -> Dict[str, Any]:
    if scope_version not in ("v1", "v2"):
        raise ValueError("unknown claim binding scope version")
    if scope_version == "v2":
        from services import claim_scope_v2 as scope2
        extract_numbers = lambda value: scope2.numbers(value, _numbers, _canon_number)
    else:
        extract_numbers = _numbers
    parsed = parse_references(article)
    refs = parsed["references"]
    registry = build_source_registry(records, policy)
    nodes, structure_issues = paragraphs(article)
    # 文章声明人群只读一次：人群范围判定在逐句循环里要用，且必须同源。
    audience_family = _article_audience_family(article)

    findings: List[Dict[str, Any]] = []
    claims: List[Dict[str, Any]] = []

    def emit(code: str, severity: str, node: Dict[str, Any], text: str, start: int, end: int,
             **extra: Any) -> None:
        findings.append({
            "code": code,
            "severity": severity,
            "paragraph_id": node.get("paragraph_id"),
            "section": node.get("section"),
            "view_membership": list(node.get("view_membership") or []),
            "article_start": start,
            "article_end": end,
            "text": text,
            "item_id": _claim_id(
                str(node.get("paragraph_id")), start, code,
                str(extra.get("claim_id") or "")),
            "clinical_review_complete": False,
            **extra,
        })

    # 1) 参考文献层面：来源是否存在、等级是否允许对外引用
    reference_rows = []
    for number in sorted(refs, key=int):
        ref = refs[number]
        source, reason = resolve_reference(ref, registry)
        row = {
            "reference": number,
            "pmid": ref.get("pmid"),
            "doi": ref.get("doi"),
            "local_id": ref.get("local_id") or "",
            "locator": ref.get("locator") or "",
            "page": ref.get("page") or "",
            "title": ref.get("title"),
            "resolved": bool(source),
            "tier": source["tier"] if source else None,
            "tier_label": source["tier_label"] if source else None,
            "public_citation_allowed": bool(source and source["public_citation_allowed"]),
            "reason": reason,
        }
        reference_rows.append(row)
        if reason == "reference_identity_unverifiable":
            emit("reference_identity_unverifiable", "hard_fail", {"paragraph_id": None, "section": "REF_LIST"},
                 ref.get("text") or "", 0, 0, reference=number,
                 reason="参考文献既无 PMID/DOI，也无法对齐本次检索证据")
        elif reason:
            emit(reason, "hard_fail", {"paragraph_id": None, "section": "REF_LIST"},
                 ref.get("text") or "", 0, 0, reference=number,
                 reason="参考文献无法在本次检索证据中定位")
        elif source and not source["public_citation_allowed"]:
            emit("reference_tier_not_public_citation", "hard_fail",
                 {"paragraph_id": None, "section": "REF_LIST"}, ref.get("text") or "", 0, 0,
                 reference=number, tier=source["tier"], tier_label=source["tier_label"],
                 reason="来源等级不允许作为对外引用（仅 assist_explanation/internal_reference）")
    if parsed["duplicates"]:
        emit("reference_number_duplicated", "manual_review",
             {"paragraph_id": None, "section": "REF_LIST"}, "", 0, 0,
             references=parsed["duplicates"])

    # 2) 段落句子层面：逐条论断绑定
    source_cache: Dict[str, Dict[str, Any]] = {}
    for node in nodes:
        if node["kind"] != "prose":
            continue
        for sentence in _iter_sentences(article, node):
            text = sentence["text"]
            numbers = extract_numbers(text)
            need = (_evidence_need(text) if scope_version == "v1" else
                    scope2.evidence_need(text, _evidence_need, numbers, bool(_CITE.search(text))))
            if not need:
                continue
            citations = list(dict.fromkeys(_CITE.findall(text)))
            entry = {
                "claim_id": _claim_id(sentence["paragraph_id"], sentence["article_start"]),
                "paragraph_id": sentence["paragraph_id"],
                "section": sentence["section"],
                "view_membership": sentence["view_membership"],
                "is_summary": sentence["is_summary"],
                "article_start": sentence["article_start"],
                "article_end": sentence["article_end"],
                "text": text,
                "need": need,
                "numbers": [{"value": value, "unit": unit} for value, unit in numbers],
                "citations": citations,
                "bindings": [],
                "status": "unbound",
                "clinical_review_complete": False,
            }
            if not citations:
                entry["status"] = "citation_missing"
                emit("claim_citation_missing", "manual_review", node, text,
                     sentence["article_start"], sentence["article_end"],
                     claim_id=entry["claim_id"], need=need)
                claims.append(entry)
                continue
            # 多引用句的常见形态是"立场声明给范围[1]，系统综述给折点[2]"：
            # 每个数字只要能在**任一**被引来源里找到即可，不能要求每一条来源
            # 都包含句子的全部数字，否则会把真实合规的多引用判成造假。
            resolved = []
            checked = []
            for number in citations:
                ref = refs.get(number)
                if ref is None:
                    emit("claim_reference_number_missing", "hard_fail", node, text,
                         sentence["article_start"], sentence["article_end"],
                         claim_id=entry["claim_id"], reference=number)
                    entry["bindings"].append({"reference": number, "status": "reference_missing"})
                    continue
                source = source_cache.get(number)
                if source is None:
                    found, reason = resolve_reference(ref, registry)
                    source = found or {"_unresolved": reason, "tier": None, "tier_label": None,
                                       "public_citation_allowed": False, "title": ref.get("title"),
                                       "pmid": ref.get("pmid"), "doi": ref.get("doi"), "content": ""}
                    source_cache[number] = source
                if source.get("_unresolved"):
                    entry["bindings"].append({"reference": number, "status": "source_unresolved"})
                    continue
                binding = {
                    "reference": number,
                    "status": "checked",
                    "pmid": source["pmid"],
                    "doi": source["doi"],
                    "tier": source["tier"],
                    "tier_label": source["tier_label"],
                    "public_citation_allowed": source["public_citation_allowed"],
                    "numeric_basis_allowed": source["numeric_basis_allowed"],
                    "source_sha256": source["content_sha256"],
                    "source_file": source.get("source_file") or "",
                    "locator": source.get("locator") or "",
                    "page": source.get("page") or "",
                }
                entry["bindings"].append(binding)
                if not source["public_citation_allowed"]:
                    binding["status"] = "tier_blocked"
                    emit("claim_source_tier_not_public_citation", "hard_fail", node, text,
                         sentence["article_start"], sentence["article_end"],
                         claim_id=entry["claim_id"], reference=number,
                         tier=source["tier"], tier_label=source["tier_label"])
                    # 用途被拒不等于来源里没有这个数：仍把来源放进证据池，
                    # 让"数值可核但用途不允许"能被单独看见。
                    checked.append((number, source, binding))
                    continue
                resolved.append((number, source, binding))
                checked.append((number, source, binding))

            supporting = None
            supporting_source = None
            if numbers:
                missing = sorted({
                    value for value, _ in numbers
                    if not any(value in _source_number_cache(source) for _, source, _ in checked)
                })
                for _, source, binding in checked:
                    binding["matched_values"] = [
                        value for value, _ in numbers if value in _source_number_cache(source)
                    ]
                for _, source, binding in resolved:
                    hit = [value for value, _ in numbers if value in _source_number_cache(source)]
                    binding["matched_values"] = hit
                    if hit:
                        # 数值逐字命中只是必要条件。numeric_basis 只允许 A_official：
                        # B 级文献可用于对外引用，但不能作为数值计算/图表依据。
                        # 这里必须在绑定阶段拦住，否则下游只看到"数值命中"就当成可发布。
                        if not source["numeric_basis_allowed"]:
                            binding["status"] = "numeric_basis_blocked"
                            emit("claim_numeric_basis_not_allowed", "hard_fail", node, text,
                                 sentence["article_start"], sentence["article_end"],
                                 claim_id=entry["claim_id"], reference=binding["reference"],
                                 tier=source["tier"], tier_label=source["tier_label"],
                                 matched_values=hit,
                                 reason="该来源等级不允许作为数值依据（numeric_basis 仅 A_official）；"
                                        "即使数值逐字命中也不能绑定")
                            continue
                        binding["fragment"] = _fragment_around(source.get("content"), hit)
                        binding["fragment_sha256"] = hashlib.sha256(
                            str(binding["fragment"]).encode()).hexdigest()
                        if supporting is None:
                            supporting = binding
                            supporting_source = source
                    else:
                        binding["status"] = "no_numeric_overlap"
                if missing:
                    fragment = ""
                    if resolved:
                        fragment = _fragment_around(resolved[0][1].get("content"), missing)
                    # 表格 OCR 连写（99119100）或丢小数点（05 表示 0.5）不当作正常数值，
                    # 也不硬判"来源没有"：单独标成需人工回原文核对的条目，
                    # 剩余确实缺失的值仍走硬失败。
                    ocr_tokens = sorted({
                        token for _, source, _ in resolved
                        for token in _source_ocr_ambiguous_tokens(source.get("content") or "")
                    })
                    if scope_version == "v2":
                        ocr_tokens = sorted(set(ocr_tokens) | {
                            token for _, source, _ in resolved
                            for token in scope2.ambiguous_age_tokens(source.get("content") or "")
                        })
                    ambiguous = [
                        value for value in missing
                        if any(str(value).replace(".", "").lstrip("-") in token
                               for token in ocr_tokens)
                    ]
                    if ambiguous:
                        emit("claim_source_number_ocr_glued", "manual_review", node, text,
                             sentence["article_start"], sentence["article_end"],
                             claim_id=entry["claim_id"], references=citations,
                             missing_values=ambiguous, glued_runs=ocr_tokens[:6],
                             locators=[source.get("locator") or "" for _, source, _ in resolved],
                             reason="来源数字被 OCR 连写或丢失小数点（如 99119100、05 表示 0.5），"
                                    "无法确定原值；请按 locator 回原文核对，不能按单个数值采信")
                    remaining = [value for value in missing if value not in ambiguous]
                    if remaining:
                        emit("claim_value_not_in_source", "hard_fail", node, text,
                             sentence["article_start"], sentence["article_end"],
                             claim_id=entry["claim_id"], references=citations,
                             missing_values=remaining,
                             pmids=[source["pmid"] for _, source, _ in resolved],
                             fragment=fragment)
            else:
                same_language_rejected = []
                cross_language = False
                for number, source, binding in resolved:
                    ok, shared, terms = _supported_by_anchors(text, source)
                    binding["shared_terms"] = terms[:12]
                    binding["shared_term_count"] = shared
                    if ok is None:
                        binding["status"] = "cross_language_unchecked"
                        cross_language = True
                        continue
                    if not ok:
                        binding["status"] = "conclusion_missing"
                        same_language_rejected.append((number, source, terms))
                        continue
                    binding["fragment"] = _fragment_around(source.get("content"), terms[:3])
                    binding["fragment_sha256"] = hashlib.sha256(
                        str(binding["fragment"]).encode()).hexdigest()
                    if supporting is None:
                        supporting = binding
                        supporting_source = source
                if same_language_rejected and not supporting:
                    number, source, terms = same_language_rejected[0]
                    emit("claim_conclusion_not_in_source", "hard_fail", node, text,
                         sentence["article_start"], sentence["article_end"],
                         claim_id=entry["claim_id"], reference=number,
                         pmid=source["pmid"], tier=source["tier"],
                         fragment=_fragment_around(source.get("content"), terms[:3]))
                elif cross_language and not supporting:
                    emit("claim_conclusion_cross_language_unchecked", "manual_review", node, text,
                         sentence["article_start"], sentence["article_end"],
                         claim_id=entry["claim_id"], references=citations,
                         pmids=[source["pmid"] for _, source, _ in resolved],
                         reason="来源与正文语言不同，字符级核对不可用，必须人工确认结论是否被该片段支持")

            if scope_version == "v2":
                for value, unit in numbers:
                    if unit in ("cm", "mm") and not any(
                            (value, unit) in extract_numbers(source.get("content") or "")
                            for _, source, _ in resolved):
                        emit("claim_length_unit_not_supported", "hard_fail", node, text,
                             sentence["article_start"], sentence["article_end"],
                             claim_id=entry["claim_id"], value=value, unit=unit,
                             reason="长度数值与单位必须同时在被引来源出现，不能用同数字其他量纲顶替")
                    if unit == "dimensionless_ratio":
                        emit("claim_ratio_basis_pending", "manual_review", node, text,
                             sentence["article_start"], sentence["article_end"],
                             claim_id=entry["claim_id"], value=value,
                             reason="比值进入核查范围；仍须确认指标名称、定义与阈值方向，不自动判整句支持")
            if supporting:
                # 整句层面：数值/结论词命中之后，再看被引原文是否在同一句里
                # 也出现了论断的实体、对象、人群、时间、口径、频次、因果与建议强度。
                # 这是确定性词面对齐，不是语义蕴含，也不调用模型。
                assessment = assess_sentence_support(
                    text, supporting_source or {}, numbers,
                    paragraph_text=node.get("text") or "",
                    audience_family=audience_family)
                entry["support_assessment"] = assessment
                for issue in assessment.get("issues") or []:
                    emit(issue["code"], issue["severity"], node, text,
                         sentence["article_start"], sentence["article_end"],
                         claim_id=entry["claim_id"], reference=supporting["reference"],
                         support_status=assessment["status"],
                         **(issue.get("detail") or {}))
                if assessment["status"] == "contradicted":
                    # 口径/频次/人数被来源证伪时，不能作为公开证据展示。
                    entry["status"] = "surface_contradiction"
                else:
                    entry["status"] = "machine_bound_pending_human_review"
            if supporting and entry["status"] == "machine_bound_pending_human_review":
                entry["support"] = {
                    "reference": supporting["reference"],
                    "pmid": supporting.get("pmid"),
                    "doi": supporting.get("doi"),
                    "tier": supporting.get("tier"),
                    "tier_label": supporting.get("tier_label"),
                    "fragment": supporting.get("fragment"),
                    "fragment_sha256": supporting.get("fragment_sha256"),
                    "source_file": supporting.get("source_file") or "",
                    "locator": supporting.get("locator") or "",
                    "page": supporting.get("page") or "",
                }
            elif entry["status"] == "unbound":
                entry["status"] = "unresolved"
            claims.append(entry)

    # 2.5) 图表块层面：来源可定位、数值在原文、开闭区间未被改窄。
    #      图表不是论断，但图注论断（"图中四行…"）承担了它的解释责任：
    #      命中时就挂到紧随其后的图注论断上，避免问题悬空、审核表里看不到。
    chart_findings = _chart_evidence_findings(article, records)
    for item in chart_findings:
        caption = next((claim for claim in claims
                        if claim["article_start"] >= item["article_end"]
                        and "图" in str(claim.get("text") or "")), None)
        node = {"paragraph_id": caption["paragraph_id"] if caption else None,
                "section": caption["section"] if caption else "CHART",
                "view_membership": list(caption.get("view_membership") or [])}
        emit(item["code"], item["severity"], node,
             str(caption.get("text") or "") if caption else "",
             item["article_start"], item["article_end"],
             claim_id=caption["claim_id"] if caption else item["code"],
             **(item.get("detail") or {}))

    # 3) 三档一致性
    tier = check_tier_consistency(article, nodes, claims, ledger, emit, refs)

    # 4) 公开端证据（每段结论 → 来源与等级）
    public_evidence = []
    for claim in claims:
        if claim["status"] != "machine_bound_pending_human_review" or not claim.get("support"):
            continue
        public_evidence.append({
            "paragraph_id": claim["paragraph_id"],
            "section": claim["section"],
            "article_start": claim["article_start"],
            "article_end": claim["article_end"],
            "text": claim["text"],
            "views": claim["view_membership"],
            "source": {
                "reference": claim["support"]["reference"],
                "pmid": claim["support"].get("pmid") or "",
                "doi": claim["support"].get("doi") or "",
                "tier": claim["support"].get("tier"),
                "tier_label": claim["support"].get("tier_label"),
                "fragment": claim["support"].get("fragment"),
                "fragment_sha256": claim["support"].get("fragment_sha256"),
                "source_file": claim["support"].get("source_file") or "",
                "locator": claim["support"].get("locator") or "",
                "page": claim["support"].get("page") or "",
            },
            "verdict": "machine_bound_pending_human_review",
            "sentence_support": {
                "status": (claim.get("support_assessment") or {}).get("status",
                                                                      "not_evaluated"),
                "method": (claim.get("support_assessment") or {}).get("method"),
                "alignment": (claim.get("support_assessment") or {}).get("alignment"),
                "model_calls": 0,
                "is_semantic_review": False,
            },
            "clinical_review_complete": False,
        })

    hard = [item for item in findings if item["severity"] == "hard_fail"]
    manual = [item for item in findings if item["severity"] != "hard_fail"]
    evidence_needing = len(claims)
    bound = sum(1 for claim in claims if claim["status"] == "machine_bound_pending_human_review")
    support = _support_layers(claims, findings)
    review_items = []
    seen_item_ids = set()
    for item in manual:
        # 同一条问题可能被两条校验路径重复命中（例如同一段落同时触发两次
        # tier_limit_not_retained）。逐条审核表按 item_id 去重，避免一条结论
        # 被算成两条、或审核人被迫对同一句重复签字。
        if item["item_id"] in seen_item_ids:
            continue
        seen_item_ids.add(item["item_id"])
        review_items.append({
            "item_id": item["item_id"],
            "kind": "citation" if item["code"].startswith(("claim_", "reference_")) else "tier",
            "code": item["code"],
            "severity": item["severity"],
            "paragraph_id": item.get("paragraph_id"),
            "section": item.get("section"),
            "views": item.get("view_membership") or [],
            "article_start": item.get("article_start"),
            "article_end": item.get("article_end"),
            "text": item.get("text"),
            "question": _question_for(item["code"]),
            "ai_precheck": "pending",
            "human_decision": "pending",
            "comment": "",
        })
    return {
        "schema_version": 1,
        **({"binding_scope_version": scope2.VERSION} if scope_version == "v2" else {}),
        "scope": "deterministic_citation_binding_and_tier_consistency_not_clinical_truth",
        "article_sha256": hashlib.sha256(article.encode()).hexdigest(),
        "references": reference_rows,
        "claims": claims,
        "findings": findings,
        "chart_findings": chart_findings,
        "tier_consistency": tier,
        "public_evidence": public_evidence,
        "review_packet": {
            "items": review_items,
            "counts": {"pending": len(review_items), "ai_precheck": 0, "human_decided": 0},
            "ai_precheck_is_not_approval": True,
        },
        "counts": {
            "evidence_needing_claims": evidence_needing,
            "machine_bound": bound,
            "surface_contradiction": sum(
                1 for claim in claims if claim["status"] == "surface_contradiction"),
            "hard_errors": len(hard),
            "manual_review": len(manual),
        },
        "coverage": {
            "evidence_needing": evidence_needing,
            "bound": bound,
            "uncited": sum(1 for claim in claims if claim["status"] == "citation_missing"),
            "ratio": round(bound / evidence_needing, 4) if evidence_needing else None,
        },
        "support_layers": support["layers"],
        "public_summary": support["public_summary"],
        "structure_issues": structure_issues,
        "hard_fail": bool(hard),
        "requires_review": True,
        "clinical_review_complete": False,
        "automatic_publication_allowed": False,
    }


def _question_for(code: str) -> str:
    return {
        "claim_citation_missing": "该句有可核对的数量或结论，但没有 [n] 引用：请补来源，或改写为不依赖证据的表述。",
        "claim_numeric_basis_not_allowed": "该来源等级不允许作为数值依据（numeric_basis 仅 A_official）：请改用官方/标准原件，或删除该数值结论。",
        "reference_number_duplicated": "参考文献编号重复：请合并为同一来源或重新编号。",
        "tier_summary_not_traceable": "速读档的关键数值没有指向核心论断来源：请补引用编号或在正文标明来源。",
        "tier_limit_not_retained": "某一档提到数值时省略了适用范围/不确定性：请确认是否会造成误读。",
        "claim_conclusion_cross_language_unchecked": "正文与来源语言不同，机器无法做字符级核对：请人工读原文确认该结论是否被支持。",
        "claim_source_number_ocr_glued": "来源表格数字被 OCR 连写（如 99119100），无法确定原值：请按 locator 回原文核对，不得按单个数值采信。",
        "tier_value_outside_ledger": "该数值不在已登记的核心论断内：请确认是否为同一来源下的亚人群建议，并补登记或改写。",
        "claim_measure_basis_mismatch": "同一数字在来源里对应的是另一种计量口径（如总纤维/不溶性纤维、μg RE/RAE）：请改用同一口径的来源，或改写为来源实际测量的指标。",
        "claim_measure_basis_unstated": "来源没有写明该数值的计量口径：请回原文确认基准，不能按同数字直接采信。",
        "claim_frequency_basis_mismatch": "来源给的是时间间隔/餐次中的一种，论断改成了另一种：请按来源原意改写，不能把 3–4 小时当 3–4 餐。",
        "claim_mean_to_headcount_inference": "该数字在来源中是平均量而非人数：请回原文核对样本量，不能由平均值反推人数。",
        "claim_causal_overreach": "来源只报告相关/关联，论断写成了因果：请降级为相关性表述，或补充能证明因果的研究。",
        "claim_qualifier_dropped": "来源带有适用条件或不确定性，论断改成了绝对表述：请把限定语（人群/前提/可能性）补回。",
        "claim_recommendation_strength_overreach": "来源是可选择/可酌情表述，论断改成了必须/应当：请按来源强度降级。",
        "claim_object_mismatch": "论断讨论的对象与来源讨论的对象不同（如总蛋白 vs 乳清蛋白）：数字相同也不构成支持。",
        "claim_population_scope_not_retained": "文章面向普通成人，被引来源却是专病人群口径（成人肥胖/成人糖尿病等），该句及其段落都没有保留人群与前提：请补人群边界，或改用普通成人来源。",
        "claim_population_mismatch": "论断适用人群在来源中没有出现：请换用对应人群的来源，或改写适用范围。",
        "claim_time_window_mismatch": "论断的时间窗与来源不同：请按来源的时间窗改写。",
        "claim_source_version_mismatch": "论断引用的是另一版指南/标准：请核对版本号并按当前版本改写。",
        "claim_sentence_support_undetermined": "来源与论断只有部分词面重叠，机器无法判定整句是否被支持：请人工读原文判定（不按分数放行）。",
        "claim_sentence_support_cross_language_unchecked": "正文与来源语言不同，整句层面无法做字符级核对：请人工确认，不能视为已支持。",
        "claim_sentence_support_insufficient": "来源中找不到与论断讲同一件事的句子：请确认引用是否挂错。",
        "claim_sentence_support_not_evaluable": "该句没有可对齐的实体词或来源没有正文：无法做整句核对，请人工确认。",
        "claim_numbers_only_no_sentence_support": "数值能在来源中找到，但来源没有一句在讲论断的这件事：数字命中不能替代整句支持，请补正确来源或改写。",
    }.get(code, "请人工判断该条机器标记。")


def _unit_family(unit: Any) -> str:
    """把 g/kg 与 g/kg/天 视为同一量纲族，用于跨档比对；不改变账本的原始单位。"""
    return re.sub(r"/(?:day|d)$", "", canonical_unit(unit) or "")


def check_tier_consistency(
    article: str,
    nodes: List[Dict[str, Any]],
    claims: List[Dict[str, Any]],
    ledger: Optional[Dict[str, Any]],
    emit,
    refs: Dict[str, Any],
) -> Dict[str, Any]:
    """三档（速读/深度/综述）数值与方向一致性。只在可机械判定时判失败。"""
    tiers = {"short": [], "medium": [], "long": []}
    for claim in claims:
        for view in claim["view_membership"]:
            if view in tiers:
                tiers[view].append(claim)
    configured = bool(ledger and ledger.get("configured"))
    core_claims = [c for c in (ledger or {}).get("claims", []) if c.get("binding_status") == "located_pending_review"]
    hard: List[str] = []
    manual: List[str] = []
    provenance = {name: [] for name in tiers}
    outside_seen = set()
    numeric_mentions = {name: [] for name in tiers}

    def allowed_sets(claim):
        base = [round(float(value), 6) for value in claim.get("values") or []]
        return [base] + [
            [round(float(value), 6) for value in choice]
            for choice in claim.get("allowed_rounded_values") or []
        ]

    def matches(mentioned, claim):
        unit = _unit_family(claim.get("unit"))
        if not all(_unit_family(item_unit) == unit for item_unit in mentioned["units"]):
            return False
        return any(
            len(mentioned["values"]) == len(choice)
            and all(abs(a - b) < 1e-9 for a, b in zip(mentioned["values"], choice))
            for choice in allowed_sets(claim)
        )

    # 跨档矛盾：只比"数字前面同一段话"的数值。不同段话里的不同数值可能是
    # 不同亚人群建议（如"热量限制期 2.3–3.1"），不能算矛盾。
    for name, rows in tiers.items():
        for row in rows:
            if not row["numbers"]:
                continue
            first = re.search(r"\d", row["text"])
            if not first:
                continue
            prefix = re.sub(r"[^\u4e00-\u9fff]", "", normalized(row["text"][max(0, first.start() - 14):first.start()]))
            if len(prefix) < 3:
                continue
            numeric_mentions[name].append({
                "prefix": prefix,
                "values": [round(float(item["value"]), 6) for item in row["numbers"]],
                "units": [item["unit"] for item in row["numbers"]],
                "row": row,
            })
    tier_names = [name for name in numeric_mentions if numeric_mentions[name]]
    for index, left in enumerate(tier_names):
        for right in tier_names[index + 1:]:
            for a in numeric_mentions[left]:
                for b in numeric_mentions[right]:
                    if a["prefix"] != b["prefix"] or a["values"] == b["values"]:
                        continue
                    if not all(_unit_family(u) == _unit_family(v) for u, v in zip(a["units"], b["units"])):
                        continue
                    hard.append("tier_value_conflict_between_tiers")
                    emit("tier_value_conflict_between_tiers", "hard_fail",
                         {"paragraph_id": b["row"]["paragraph_id"], "section": b["row"]["section"],
                          "view_membership": b["row"]["view_membership"]},
                         b["row"]["text"], b["row"]["article_start"], b["row"]["article_end"],
                         views={left: a["values"], right: b["values"]}, prefix=a["prefix"],
                         reason="同一表述在不同篇幅里给出了不同数值")

    for claim in core_claims:
        values = [round(float(value), 6) for value in claim.get("values") or []]
        unit = _unit_family(claim.get("unit"))
        for name, rows in tiers.items():
            for row in rows:
                numbers = [item for item in row["numbers"] if _unit_family(item["unit"]) == unit]
                if not numbers:
                    continue
                mentioned = {
                    "values": [round(float(item["value"]), 6) for item in numbers],
                    "units": [item["unit"] for item in numbers],
                }
                owns = matches(mentioned, claim)
                if owns:
                    provenance[name].append({
                        "claim_id": claim["claim_id"], "values": mentioned["values"], "unit": unit,
                        "source_pmid": claim.get("source_pmid"),
                    })
                elif any(matches(mentioned, other) for other in core_claims):
                    continue  # 这条数字归另一条核心论断，交给那条去比对
                else:
                    # 账本只登记了核心论断；"热量限制期 2.3–3.1"这类同一来源下的
                    # 亚人群建议不在账本里，不能直接判成矛盾。交给人工判断。
                    key = (row["article_start"], tuple(mentioned["values"]))
                    if key in outside_seen:
                        continue
                    outside_seen.add(key)
                    manual.append("tier_value_outside_ledger")
                    emit("tier_value_outside_ledger", "manual_review",
                         {"paragraph_id": row["paragraph_id"], "section": row["section"],
                          "view_membership": row["view_membership"]},
                         row["text"], row["article_start"], row["article_end"],
                         claim_id=claim["claim_id"], view=name, unit=unit,
                         stated=mentioned["values"], ledger_values=values,
                         reason="该档数值不在已登记的核心论断内，需人工确认是否为同一来源下的亚人群建议")
                if owns and not _LIMIT_MARKERS.search(row["text"]):
                    if name in ("short", "medium"):
                        manual.append("tier_limit_not_retained")
                        emit("tier_limit_not_retained", "manual_review",
                             {"paragraph_id": row["paragraph_id"], "section": row["section"],
                              "view_membership": row["view_membership"]},
                             row["text"], row["article_start"], row["article_end"],
                             claim_id=claim["claim_id"], view=name,
                             reason="较短篇幅提到核心数值时未保留适用范围/不确定性")
                if owns and _NEGATED_GAIN.search(row["text"]):
                    provenance[name][-1]["direction"] = "no_extra_gain"
                elif owns and _POSITIVE_GAIN.search(row["text"]):
                    provenance[name][-1]["direction"] = "extra_gain"

    # 同一数值在不同档的方向性结论相反 → 硬失败
    for value in {item for rows in provenance.values() for row in rows for item in row["values"]}:
        directions = {}
        for name, rows in provenance.items():
            for row in rows:
                if value in row["values"] and row.get("direction"):
                    directions.setdefault(row["direction"], set()).add(name)
        if "no_extra_gain" in directions and "extra_gain" in directions:
            hard.append("tier_direction_conflict")
            emit("tier_direction_conflict", "hard_fail",
                 {"paragraph_id": None, "section": "SUMMARY_ALL"}, "", 0, 0,
                 value=value, views={key: sorted(value) for key, value in directions.items()},
                 reason="同一数值在不同篇幅的增益方向相反")

    # 速读/深度摘要里的数值必须能追到引用，否则只是"看起来同源"
    summary_numbers = 0
    summary_cited = 0
    for name in ("short", "medium"):
        for row in tiers[name]:
            if not row.get("is_summary") or not row["numbers"]:
                continue
            summary_numbers += 1
            if row["citations"]:
                summary_cited += 1
            else:
                manual.append("tier_summary_not_traceable")
                emit("tier_summary_not_traceable", "manual_review",
                     {"paragraph_id": row["paragraph_id"], "section": row["section"],
                      "view_membership": row["view_membership"]},
                     row["text"], row["article_start"], row["article_end"],
                     claim_id=row["claim_id"], view=name,
                     reason="摘要中的关键数值没有引用编号，无法追到具体来源")

    return {
        "configured": configured,
        "core_claims": [claim["claim_id"] for claim in core_claims],
        "provenance": provenance,
        "summary_numeric_claims": summary_numbers,
        "summary_cited": summary_cited,
        "hard_errors": sorted(set(hard)),
        "manual_review": sorted(set(manual)),
        "basis": "core_claim_values_and_citation_provenance",
        "clinical_review_complete": False,
        "automatic_publication_allowed": False,
    }
