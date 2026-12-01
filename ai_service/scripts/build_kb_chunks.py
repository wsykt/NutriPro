# -*- coding: utf-8 -*-
"""知识库切分与题库对齐校验（T7 前置）。

为什么必须先做这个
------------------
题库的 `relevant_ids` 是 `库内路径#定位串`，比如：

    01_基础标准/05_术语表.md#优质蛋白
    01_基础标准/03_指南/中国居民膳食指南2022.md#准则三

定位串精确到**章节或条目**，不是整篇文件。

如果直接拿 45 个整篇 md 当检索单元（有的 4 万字符），
"命中一篇 4 万字的术语表"会被算作命中 —— 但那一节可能根本没被检索到。
这样算出来的 Hit@5 是**虚高**的，比没有分数更危险。

所以要先切分到"定位串"这一级，让 chunk id 能和 relevant_ids 精确对上。

三种定位串
----------
1. **标题**：`## 准则三` → anchor = `准则三`
2. **列表项**：`- **优质蛋白**：...` → anchor = `优质蛋白`
3. **页码锚点**：`<!-- page 12 -->` → anchor = `page=12`

不同文件用不同方式（术语表用列表项、指南用标题、新入库 PDF 用页码），
所以要三级都切。

用法
----
    python scripts/build_kb_chunks.py --md-dir <知识库/md> --dataset <题库.json> --out chunks.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 定位串的三类来源
RE_HEADING = re.compile(r"^(#{2,4})\s+(.+?)\s*$")
RE_BULLET_TERM = re.compile(r"^-\s+\*\*(.+?)\*\*\s*[：:]")
RE_PAGE_ANCHOR = re.compile(r"<!--\s*page\s+(\d+)\s*-->")

# 清理 anchor：去掉 markdown 强调、行内代码、多余空白
RE_STRIP = re.compile(r"[*_`\[\]（）()]")

# chunk 的最大长度（按段落切，不硬切；严格不超）。
#
# 实测（迁移包 v5，3702 条）旧行为只对 page 类型限长：
#     中位数 98 字，但 796 条超过 600 字，48 条超过 3000 字
#     最长一条 177224 字（`01_膳食指南与营养标准.md#营养标准`）
# BGE 上限 512 token，中文约 1 字 1 token —— 那条向量只看得见前约 500 字，
# **整库 60.4% 的字符对向量检索不可见**。
#
# 400 是量出来的，不是拍的。BM25 离线对比（108 道证据题）：
#
#   | 上限 | 条数 | 截断字符占比 | Hit@5 chunk | Hit@5 file |
#   |------|------|--------------|-------------|------------|
#   | 不限(现状) | 3702 | 60.4% | 19.4% | 61.1% |
#   | 300  | 10645 | 0.0% | 17.6% | 83.3% |
#   | 350  | 9524  | 0.0% | 17.6% | 84.3% |
#   | **400** | **8766** | **0.0%** | **18.5%** | **87.0%** |
#   | 450  | 7948  | 0.0% | 17.6% | 84.3% |
#   | 500  | 7471  | 0.0% | 18.5% | 84.3% |
#
# 400 在文件级命中最高、chunk 级与基线只差 1 题，取它。
MAX_CHUNK_CHARS = 400
# 兼容旧名（有脚本/文档引用）
MAX_PAGE_CHUNK_CHARS = MAX_CHUNK_CHARS

# 长内容拆成多段时，第 2 段起的 id 后缀。
# 用 `#part2` 而不是 `#2`：`#2` 已经被"同名 anchor 去重"占用了
# （同一文件里多个 `## 结论` 会拿到 `#2`、`#3`），两者语义不同：
#   `#part2` = 同一节被切开 → 检索时应视为同一条，去重
#   `#2`     = 不同节的同名标题 → 检索时应视为不同条，保留
PART_SUFFIX = "#part"


@dataclass
class Chunk:
    id: str              # `相对路径#anchor`，与题库 relevant_ids 同构
    path: str            # 库内相对路径
    anchor: str          # 定位串
    kind: str            # heading / bullet / page / whole
    text: str
    chars: int


def normalize_anchor(raw: str) -> str:
    """把定位串规范化到与题库一致的形式。

    题库里写的是 `#优质蛋白`、`#准则三`、`#page=12`，
    正文里可能是 `**优质蛋白**`、`## 准则三`、`<!-- page 12 -->`。

    只做最小规范化：去 markdown 标记、去首尾空白。
    **不做同义词映射** —— 对不上就如实报告对不上，不要"猜"。
    """
    s = RE_STRIP.sub("", raw or "").strip()
    s = re.sub(r"\s+", " ", s)
    # 去掉编号前缀。
    #
    # 原文标题是 `### 5.2 表1优质蛋白质判定参考值`，题库写的是
    # `#表1优质蛋白质判定参考值` —— 差在 `5.2 `。不去掉前缀就永远对不上。
    #
    # 只去掉"数字+点 + 空格 + 中文"这种形态：
    # - `5.2 表1...` → `表1...`  ✅
    # - `1.0-1.2`    → 保持不变  （这是数值范围，不是编号）
    s = re.sub(r"^\d+(?:\.\d+)*\s+(?=[\u4e00-\u9fff])", "", s)
    # 中文序号：`一、` `（一）`
    s = re.sub(r"^[（(]?[一二三四五六七八九十]+[）)、.]\s*", "", s)
    return s


RE_TABLE_TITLE = re.compile(r"^(表\s*\d+|附录\s*[A-Z]|附表)")


def is_table_title(line: str, next_nonempty: str) -> bool:
    """判断这一行是不是"表格标题"。

    语料里表格标题**不是** markdown 标题，是普通文本行：

        表1 GI的分类要求

        | GI分类 | 要求 |
        | --- | --- |
        | 低GI | 0<GI≤55 |

    如果不识别它，这一行会被并进上一节，表格也跟着走 ——
    于是题库的 `#表1 GI的分类要求` 永远定位不到。

    判定条件：短行 + 不是表格行本身 + 下一非空行以 `|` 开头。
    """
    t = (line or "").strip()
    if not t or t.startswith("|") or len(t) > 50:
        return False
    if not next_nonempty.strip().startswith("|"):
        return False
    return True


def looks_like_heading(text: str) -> bool:
    """判断 `##` 后面这行到底是标题还是被误标的正文。

    PDF 转 md 时经常把正文行也加上 `##`，实测样本：

        ## ··603                                    ← 页眉残留
        ## 2024年5月                                ← 日期
        ## Email：xmchen301@126.com                 ← 邮箱
        ## 国CKD患者营养不良的患病率为22.5%~58.5%；血   ← 半句话

    如果按这些"标题"切分，切出来全是碎片 —— 那是语料转换质量问题，
    不是切分逻辑能救的。但至少要**识别出来**，别让它们污染 chunk 边界。
    """
    t = (text or "").strip()
    if not t:
        return False
    if len(t) > 40:
        return False                       # 标题不会这么长
    if t.endswith(("。", "；", "，", ",", ";", "：", ":")):
        return False                       # 以标点结尾 = 正文
    # 句中含句号/分号 = 正文。
    # 实测样本 `国CKD患者营养不良的患病率为22.5%~58.5%；血` 结尾是「血」，
    # 只看结尾会被误判成标题；但标题几乎不会用分号。
    # 顿号（、）不算 —— 「准则三 多吃蔬果、奶类、全谷、大豆」是正常标题。
    if "。" in t or "；" in t or ";" in t:
        return False
    if "@" in t or "http" in t.lower():
        return False                       # 邮箱/网址
    if re.fullmatch(r"[\d\s年月日.·\-]+", t):
        return False                       # 纯日期/页码
    return True


def split_paragraphs(text: str, max_chars: int = MAX_CHUNK_CHARS, *,
                     strict: bool = True) -> List[str]:
    """把长文本按空行切成段，再把相邻短段合并到 max_chars。

    为什么不直接按长度硬切：会在句子中间断开，检索出来的片段读不通。
    按段落切能保证语义完整，合并短段是为了避免产生大量一行的碎片。

    @param strict 是否严格不超 max_chars。
           历史实现用的是 `max_chars * 2` 作为触发阈值，于是"上限"实际是 2 倍
           —— 设 400 却产出 799 字的 chunk，送进 BGE 仍被 512 token 截断。
           默认 True（严格）。`strict=False` 只为复现历史基线。
    """
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out: List[str] = []
    buf = ""
    # 触发阈值：严格模式就是 max_chars，历史模式是 2 倍
    trigger = max_chars if strict else max_chars * 2
    for p in paras:
        if not buf:
            buf = p
        elif len(buf) + len(p) + 1 <= max_chars:
            buf += "\n" + p
        else:
            out.append(buf)
            buf = p
        # 单段本身就超长时，按句号再切
        while len(buf) > trigger:
            cut = buf.rfind("。", 0, max_chars)
            if cut <= 0:
                # 前 max_chars 字里没有句号（表格行、长英文名等）→ 硬切。
                # **注意是 buf[:max_chars] 不是 buf[:max_chars+1]** ——
                # 后者会产出 401 字的 chunk，上限形同虚设。
                out.append(buf[:max_chars])
                buf = buf[max_chars:]
            else:
                out.append(buf[:cut + 1])
                buf = buf[cut + 1:]
    if buf:
        out.append(buf)
    return out


def _emit(rel_path: str, anchor: str, kind: str, body: str,
          max_chars: Optional[int], enabled: bool = True,
          strict: bool = True) -> List[Chunk]:
    """把一段内容变成 chunk。超长时按段落切开，**id 加 `#partN` 后缀**。

    为什么所有类型都要切，不只 page：
    `## 营养标准` 下面挂 17.7 万字的情况真实存在。那条 chunk 送进 BGE 后
    被截到 512 token，剩下的内容对向量检索完全不可见 —— 等于没入库。

    为什么用 `#partN` 而不是复用 `#2`：
    `#2` 是"同名 anchor 去重"用的（同一文件里多个 `## 结论`），
    那些是**不同内容**，检索时应该分开；`#partN` 是**同一节被切开**，
    检索时应该合并。两者混用会让去重逻辑没法区分。

    @param enabled False 时不做长度切分（用于复现"只切 page"的历史基线）
    """
    a = normalize_anchor(anchor)
    if not enabled or not max_chars or len(body) <= max_chars:
        return [Chunk(id=f"{rel_path}#{a}", path=rel_path, anchor=a,
                      kind=kind, text=body, chars=len(body))]

    out: List[Chunk] = []
    for i, part in enumerate(split_paragraphs(body, max_chars, strict=strict)):
        suffix = "" if i == 0 else f"{PART_SUFFIX}{i + 1}"
        out.append(Chunk(id=f"{rel_path}#{a}{suffix}", path=rel_path, anchor=a,
                         kind=kind, text=part, chars=len(part)))
    return out


def split_markdown(rel_path: str, text: str, *,
                   max_chunk_chars: Optional[int] = MAX_CHUNK_CHARS,
                   cap_kinds: Optional[Set[str]] = None,
                   strict: bool = True) -> List[Chunk]:
    """把一篇 md 切成 chunk。三级切分，保留每级自己的 anchor。

    @param cap_kinds 只对哪些 kind 施加长度上限。`None` = 全部。
                     传 `{"page"}` 可复现"只有 page 切分"的历史行为。
    """

    def capped(kind: str) -> bool:
        return cap_kinds is None or kind in cap_kinds
    chunks: List[Chunk] = []
    lines = text.splitlines()

    # 去掉 YAML front matter
    start = 0
    if lines and lines[0].strip() == "---":
        for i in range(1, min(len(lines), 40)):
            if lines[i].strip() == "---":
                start = i + 1
                break

    # 有页码锚点 = PDF 转的 md。这类文件标题不可信（见 looks_like_heading），
    # 所以**只用 page 切分**，把标题行当普通正文。
    has_page_anchor = any(RE_PAGE_ANCHOR.search(l) for l in lines)
    trust_headings = not has_page_anchor

    cur_heading: Optional[str] = None
    cur_kind = "whole"
    buf: List[str] = []
    page: Optional[int] = None

    def flush():
        nonlocal buf
        body = "\n".join(buf).strip()
        if body:
            anchor = cur_heading if cur_heading else (f"page={page}" if page else "全文")
            kind = cur_kind if cur_heading else ("page" if page else "whole")
            chunks.extend(_emit(rel_path, anchor, kind, body, max_chunk_chars,
                                capped(kind), strict))
        buf = []

    body_lines = lines[start:]
    for pos, line in enumerate(body_lines):
        # 下一非空行（表格标题的判定要看它）
        nxt = ""
        for k in range(pos + 1, min(pos + 4, len(body_lines))):
            if body_lines[k].strip():
                nxt = body_lines[k]
                break

        m_page = RE_PAGE_ANCHOR.search(line)
        if m_page:
            flush()
            page = int(m_page.group(1))
            cur_heading = None
            cur_kind = "page"
            continue

        m_head = RE_HEADING.match(line)
        if m_head and trust_headings and looks_like_heading(m_head.group(2)):
            flush()
            cur_heading = m_head.group(2)
            cur_kind = "heading"
            continue

        # 表格标题：普通文本行，但下一行是表格。
        # 它不是 markdown 标题，不识别的话表格会跟着上一节走。
        if trust_headings and is_table_title(line, nxt):
            flush()
            cur_heading = line.strip()
            cur_kind = "table"
            continue

        m_term = RE_BULLET_TERM.match(line)
        if m_term:
            # 列表项术语：单独成 chunk（术语表的定位串就是术语名）
            flush()
            term = m_term.group(1)
            chunks.extend(_emit(rel_path, term, "bullet", line.strip(),
                                max_chunk_chars, capped("bullet"), strict))
            continue

        buf.append(line)

    flush()
    return chunks


def load_mapping(mapping_path: Optional[str]) -> Dict[str, str]:
    """读 mapping.json：`md/文件名.md` → 云端原始路径（如 `01_基础标准/05_术语表.md`）。

    为什么必须用它：迁移包把 md 平铺了，而题库的 relevant_ids 用的是**原始路径**。
    不还原路径，覆盖率永远是 0 —— 那不是检索能力问题，是路径对不上。
    """
    if not mapping_path:
        return {}
    raw = json.loads(Path(mapping_path).read_text(encoding="utf-8"))
    out: Dict[str, str] = {}
    for item in raw:
        f = (item.get("file") or "").replace("\\", "/")
        orig = item.get("orig_path") or ""
        if not f or not orig:
            continue
        # `md/xxx.md` → `xxx.md`
        key = f.split("/", 1)[1] if "/" in f else f
        out[key] = orig
    return out


def build(md_dir: str, mapping: Optional[Dict[str, str]] = None, *,
          max_chunk_chars: Optional[int] = MAX_CHUNK_CHARS,
          cap_kinds: Optional[Set[str]] = None,
          strict: bool = True) -> List[Chunk]:
    """切分整个目录。

    @param max_chunk_chars 单 chunk 最大字符数；`None` = 不限制
    @param cap_kinds 只对哪些 kind 限长；`None` = 全部，`{"page"}` = 历史行为
    """
    root = Path(md_dir)
    mapping = mapping or {}
    out: List[Chunk] = []
    for f in sorted(root.rglob("*.md")):
        flat = f.relative_to(root).as_posix()
        # 优先用原始路径，让 chunk id 与题库 relevant_ids 同构
        rel = mapping.get(flat, flat)
        try:
            text = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = f.read_text(encoding="utf-8", errors="replace")
        out.extend(split_markdown(rel, text, max_chunk_chars=max_chunk_chars,
                                  cap_kinds=cap_kinds, strict=strict))

    # 保证 id 唯一。
    #
    # 同一文件里可能出现多个同名 anchor：`#全文`（front matter 之后的内容）、
    # `#结论`（科普文章里有多处结论）、`#深度拓展` 等。
    # ChromaDB 要求 id 唯一，重复会直接抛 DuplicateIDError。
    #
    # 处理：第一个保留原 id，后续加 `#2`、`#3`。
    # 评测比对时会去掉这个后缀（见 knowledge_gate.ref_key），所以不影响判定。
    seen: Dict[str, int] = {}
    for c in out:
        n = seen.get(c.id, 0) + 1
        seen[c.id] = n
        if n > 1:
            c.id = f"{c.id}#{n}"
    return out


def anchor_keywords(anchor: str) -> List[str]:
    """从定位串里取"用来判断 chunk 是否覆盖它"的关键词。

    题库的定位串不全是标题，有一类是**内容描述**：

        膳食纤维 25~30g
        米饭(熟) 130.0 kcal
        鸡蛋（煮）蛋白质 12.1g/100g

    这类没法靠"id 相同"匹配 —— 它们描述的是"某个数据点在哪"。
    所以取其中的中文词做包含判断。

    只取长度 >= 2 的片段，最多 3 个：太短会误命中（"g"、"1"），
    太多则要求过严（整句都要出现）。
    """
    parts = re.split(r"[\s,，:：;；()（）\[\]~～/、|=]+", anchor or "")
    # 只要含汉字的片段。
    #
    # 为什么排除纯英文/数字：`米饭(熟) 130.0 kcal` 里 `kcal` 是 4 个字符，
    # 比 `米饭` 长，按长度排序会优先选它 —— 但 `kcal` 在食物表里到处都是，
    # 毫无区分度。真正能定位的是 `米饭`。
    words = [p for p in parts
             if len(p) >= 2 and re.search(r"[\u4e00-\u9fff]", p)]

    # 长短语往往匹配不上：`血液透析蛋白质推荐` 整句去搜当然找不到，
    # 原文可能写的是「血液透析患者蛋白质」。所以对长片段再切出前段。
    expanded: List[str] = []
    for w in words:
        expanded.append(w)
        if len(w) >= 6:
            # 取前 4 字作为更宽松的探针（`血液透析蛋白质推荐` → `血液透析`）
            expanded.append(w[:4])
    words = expanded

    words.sort(key=len, reverse=True)
    return words[:5]


def check_alignment(chunks: List[Chunk], items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """题库的 relevant_ids 有多少能在 chunk 里找到。

    这个数字比 Hit@5 更重要：**如果 relevant_ids 对不上 chunk，
    无论检索多好都不可能命中** —— 那是题库和语料脱节，不是检索能力问题。
    """
    by_id = {c.id for c in chunks}
    # 宽松匹配：路径相同 + anchor 相同（忽略前后缀差异）
    by_path_anchor = {(c.path, c.anchor) for c in chunks}

    # 按路径分组，便于做内容匹配
    by_path: Dict[str, List[Chunk]] = {}
    for c in chunks:
        by_path.setdefault(c.path, []).append(c)

    total_refs = 0
    exact = 0
    loose = 0
    content = 0
    missing: List[Dict[str, str]] = []

    for item in items:
        if item.get("type") != "evidence" or item.get("status") == "blocked":
            continue
        for rid in item.get("relevant_ids") or []:
            total_refs += 1
            if rid in by_id:
                exact += 1
                continue
            path, _, anchor = rid.partition("#")
            a = normalize_anchor(anchor)
            if (path, a) in by_path_anchor:
                loose += 1
                continue
            # 第三级：路径对 + anchor 的关键词出现在某个 chunk 里
            kws = anchor_keywords(anchor)
            # **任一**关键词命中即可。
            # 要求"全部命中"过严：`血液透析蛋白质推荐` 和原文的
            # 「血液透析患者蛋白质摄入」只有前半段一致。
            hit = any(k in c.text for c in by_path.get(path, []) for k in kws) if kws else False
            # 纯英文/数字的 anchor（`CHH`、`DASH`、`PDCAAS`）没有中文关键词，
            # 退到大小写不敏感的子串匹配。
            if not hit and not kws and a:
                # 去掉 `page=N` 前缀再匹配：`page=16 CHH` 里 `page=16`
                # 是页码标记，不是内容 —— 拿整串去搜当然找不到。
                probe = re.sub(r"page=\d+", "", a).strip()
                if probe:
                    low = probe.lower()
                    hit = any(low in c.text.lower() for c in by_path.get(path, []))
            if hit:
                content += 1
            else:
                missing.append({"case": item["id"], "ref": rid, "keywords": kws})

    covered = exact + loose + content
    return {
        "chunks": len(chunks),
        "refs_total": total_refs,
        "refs_exact": exact,
        "refs_loose": loose,
        "refs_content": content,
        "refs_missing": len(missing),
        "coverage": round(covered / total_refs, 4) if total_refs else 0.0,
        "strict_coverage": round((exact + loose) / total_refs, 4) if total_refs else 0.0,
        "missing_samples": missing[:15],
        "verdict": (
            "全部对得上（含内容匹配）" if total_refs and covered == total_refs
            else "**有对不上的引用**：题库与语料不同步，先修这个再谈 Hit@5"
        ),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="知识库切分 + 题库对齐校验")
    ap.add_argument("--md-dir", required=True, help="知识库 md 目录")
    ap.add_argument("--dataset", required=True, help="题库 JSON")
    ap.add_argument("--mapping", help="mapping.json（还原 md 原始路径）")
    ap.add_argument("--out", help="chunk 输出路径")
    ap.add_argument("--report", help="对齐报告输出路径")
    args = ap.parse_args()

    mapping = load_mapping(args.mapping)
    if args.mapping:
        print(f"路径映射：{len(mapping)} 条")
    chunks = build(args.md_dir, mapping)
    from eval.knowledge_gate import load_dataset
    ds = load_dataset(args.dataset)
    items = ds["items"]

    align = check_alignment(chunks, items)

    print(f"切分结果：{align['chunks']} 个 chunk")
    print(f"题库引用：{align['refs_total']} 条")
    print(f"  精确命中 chunk: {align['refs_exact']}")
    print(f"  规范化后命中: {align['refs_loose']}")
    print(f"  内容匹配（路径对+关键词在 chunk 里）: {align['refs_content']}")
    print(f"  **对不上: {align['refs_missing']}**")
    print(f"严格覆盖率：{align['strict_coverage']:.1%}   含内容匹配：{align['coverage']:.1%}")
    print(f"结论：{align['verdict']}")

    if align["missing_samples"]:
        print("\n对不上的样例：")
        for m in align["missing_samples"]:
            print(f"  {m['case']}: {m['ref']}")

    if args.out:
        Path(args.out).write_text(
            json.dumps([asdict(c) for c in chunks], ensure_ascii=False, indent=2),
            encoding="utf-8")
        print(f"\nchunk 已写入：{args.out}")
    if args.report:
        Path(args.report).write_text(
            json.dumps(align, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"报告已写入：{args.report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
