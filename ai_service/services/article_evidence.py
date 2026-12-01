"""Conservative numeric provenance checks; this does not establish clinical truth."""
import re
from hashlib import sha256
from urllib.parse import urlsplit

# 以 % 结尾的区间：证据里常写 "8-12%"（下界不带 %），正文常写 "8%—12%"。
# 只认「数字紧跟 %」会把区间下界漏掉，导致"证据里明明有 8"却被判无依据。
_PERCENT_RANGE = re.compile(r'(?<![\d.])(\d+(?:\.\d+)?)\s*(?:[-–—~～]|至)\s*(\d+(?:\.\d+)?)\s*[%％]')


def _canon_number(raw):
    """把 8 / 8.0 / 08 归一成同一个可比较的字符串，避免精度写法差异造成漏配"""
    try:
        number = float(raw)
    except (TypeError, ValueError):
        return str(raw)
    text = f'{number:.10f}'.rstrip('0').rstrip('.')
    return text or '0'


def _percent_values(text):
    """提取文本里出现的百分数（含区间两端），统一成 '8%' 形式"""
    found = {_canon_number(m.group(1)) + '%'
             for m in re.finditer(r'(?<![\d.])(\d+(?:\.\d+)?)\s*[%％]', text or '')}
    for low, high in _PERCENT_RANGE.findall(text or ''):
        found.add(_canon_number(low) + '%')
        found.add(_canon_number(high) + '%')
    return found


def unsupported_percentages(article, evidence_texts):
    """Flag percentage values absent from retrieved evidence (never trust drafts)."""
    supported = set().union(*(_percent_values(text) for text in evidence_texts)) if evidence_texts else set()
    return sorted(_percent_values(article) - supported)


def literature_content_issue(record):
    """Reject known metadata placeholders, not judge scientific validity or relevance."""
    from html import unescape
    text = unescape(re.sub(r'<[^>]+>', ' ', str(record.get('content') or ''))).strip()
    title = str(record.get('title') or '').strip()
    if not text:
        return 'missing_content'
    if re.search(r'研究探讨[\s\S]*的相关内容', text):
        return 'title_placeholder'
    normalize = lambda value: re.sub(r'\W+', '', value).casefold()
    if title and normalize(text) == normalize(title):
        return 'title_only'
    if len(re.sub(r'\s+', '', text)) < 100:
        return 'insufficient_content'
    return None


def local_article_content_issue(record):
    """Short official web excerpts need a registered snapshot and a matching excerpt."""
    issue = literature_content_issue(record)
    if "verified_web_excerpt" not in record or issue not in (None, "insufficient_content"):
        return issue
    invalid = "invalid_verified_web_excerpt"
    receipt = record.get("verified_web_excerpt")
    if (record.get("source_tier") != "A_official" or not isinstance(receipt, dict)
            or not str(receipt.get("section") or "").strip()):
        return invalid
    if not re.fullmatch(r"[a-f0-9]{64}", str(receipt.get("snapshot_sha256") or "")):
        return invalid
    try:
        locator = urlsplit(str(record.get("locator") or ""))
    except ValueError:
        return invalid
    if locator.scheme != "https" or not locator.hostname or not locator.fragment:
        return invalid
    excerpt = str(record.get("content") or "").strip()
    if len(re.sub(r"\s+", "", excerpt)) < 20:
        return invalid
    if sha256(excerpt.encode()).hexdigest() != receipt.get("excerpt_sha256"):
        return invalid
    return None


def web_excerpt_applies_to(record, group):
    """Registered webpage excerpts are offered only to approved article audiences."""
    if "verified_web_excerpt" not in record:
        return True
    receipt = record["verified_web_excerpt"]
    groups = receipt.get("article_groups") if isinstance(receipt, dict) else None
    return isinstance(groups, list) and str(group or "").strip() in groups
