# -*- coding: utf-8 -*-
"""旧知识库迁移（从历史 Chroma 迁入当前知识库）。

为什么需要单独的校验口径
------------------------
``kb_forge.guard`` 是为**新生成条目**设计的：数字必须能在 ``source_text`` 里溯源、
来源必须命中白名单、长度 ≥120。旧库条目是**已人工审定过的存量资产**，
没有 ``source_text`` 字段、来源多是 PDF 报告名、食物成分卡天然只有几十字 ——
用新条目守卫去卡，3200 条会被拒掉九成。

所以迁移走"轻校验 + 抽样审计"：
1. **去重**：逐字重复、跨集合重复、与新库重复（字符集 Jaccard）；
2. **长度下限按集合区分**（食物成分卡 30 字、其余 60 字）；
3. **来源非空**（旧库有 0 条空来源，这条是防御性的）；
4. **护栏自检**：block 级内容的条目不入库（知识本身不能含危险建议）；
5. 写入 **暂存区**（``kb_staging``），保留原集合，promote 后生效。

风险控制：先抽样打印、人工过目，再 `--write`。
"""

import os
import re
from contextlib import contextmanager
from typing import Any, Dict, Iterable, List, Tuple

# 各集合的最小长度（食物成分卡天然短，不能一刀切 120）
MIN_LEN_BY_COLLECTION = {
    "kb_food": 30,
    "kb_guide": 60,
    "kb_crowd": 60,
    "kb_literature": 80,
}

@contextmanager
def deterministic_only():
    """临时关闭护栏的**语义层**，只保留确定性正则层。

    为什么必须：``GUARD_SEMANTIC_REVIEW_ENABLED=true`` 时，``check()`` 每次都会
    调一次云端 LLM 复核。批量校验 1800 条 = 1800 次 LLM 调用（且当前云端 402），
    进程会一直重试到被杀（实测日志停在"读入 N 条"）。
    知识条目入库只需要确定性红线检查；语义复核是给"用户回答"用的。
    """
    from config.settings import settings
    prev = getattr(settings, "GUARD_SEMANTIC_REVIEW_ENABLED", False)
    settings.GUARD_SEMANTIC_REVIEW_ENABLED = False
    try:
        yield
    finally:
        settings.GUARD_SEMANTIC_REVIEW_ENABLED = prev


_INTERCEPTOR = None


def _interceptor():
    """护栏单例（构造一次，复用——批量校验时不能逐条 new）。"""
    global _INTERCEPTOR
    if _INTERCEPTOR is None:
        from agent.validators.safety_interceptor import SafetyInterceptor
        _INTERCEPTOR = SafetyInterceptor()
    return _INTERCEPTOR


_SIG_RE = re.compile(r"[\s，。！？、；：（）()\[\]「」《》\-—·,.!?;:\"'0-9]+")


def text_signature(text: str) -> set:
    """文本签名（去标点数字后的字符集），用于近似重复判定。"""
    return set(_SIG_RE.sub("", str(text or "")))


def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def validate_legacy(entry: Dict[str, Any]) -> List[str]:
    """旧条目的轻校验；返回问题列表。"""
    doc = str(entry.get("doc") or "").strip()
    col = str(entry.get("collection") or "")
    min_len = MIN_LEN_BY_COLLECTION.get(col, 60)
    problems: List[str] = []
    if len(doc) < min_len:
        problems.append(f"过短（{len(doc)} < {min_len}）")
    if not str(entry.get("source") or "").strip():
        problems.append("缺少来源")
    # 护栏：知识条目本身不得含危险建议
    # ⚠️ 必须复用单例：每次 new 一个 SafetyInterceptor 在 1800 条上会把进程拖死
    # （2026-10-17 实测：逐条构造后进程静默退出，日志停在"读入 N 条"）。
    try:
        res = _interceptor().check(doc, target_crowd=str(entry.get("crowd") or ""))
        if res.get("level") == "block":
            problems.append("护栏判定为高风险")
    except Exception as e:
        problems.append(f"护栏不可用（fail-closed）：{type(e).__name__}")
    return problems


def dedupe(entries: Iterable[Dict[str, Any]], *,
           existing_sigs: List[set] = (), threshold: float = 0.92
           ) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """去重：逐字、批内近似、与既有库近似。返回 ``(保留, 统计)``。"""
    kept: List[Dict[str, Any]] = []
    seen_text = set()
    kept_sigs: List[set] = []
    stats = {"exact_dup": 0, "near_dup_in_batch": 0, "near_dup_existing": 0}
    for e in entries:
        doc = str(e.get("doc") or "").strip()
        if doc in seen_text:
            stats["exact_dup"] += 1
            continue
        sig = text_signature(doc)
        if any(jaccard(sig, s) >= threshold for s in kept_sigs):
            stats["near_dup_in_batch"] += 1
            continue
        if any(jaccard(sig, s) >= threshold for s in existing_sigs):
            stats["near_dup_existing"] += 1
            continue
        seen_text.add(doc)
        kept_sigs.append(sig)
        kept.append(e)
    return kept, stats


def read_legacy(chroma_path: str, collections: Iterable[str],
                batch: int = 200) -> List[Dict[str, Any]]:
    """只读地导出旧库条目（转成 kb_forge 的条目形态）。

    ⚠️ 两个坑（2026-10-17 实测）：
    1. **必须切到库目录再打开** —— 旧库的 HNSW 段在 sqlite 元数据里存的是
       **相对路径**，Chroma 按**进程 cwd** 解析。从别的目录以绝对路径打开，
       会报 ``Error loading hnsw index``（看起来像数据损坏，其实是路径没对上）。
    2. **必须分页读取** —— 一次性 ``get()`` 全量在 1000+ 条的集合上会触发
       compactor backfill 失败；``limit/offset`` 逐页读稳定。
    """
    import chromadb

    prev_cwd = os.getcwd()
    abs_path = os.path.abspath(chroma_path)
    out: List[Dict[str, Any]] = []
    try:
        os.chdir(abs_path)          # 坑 1：让相对 HNSW 路径解析到库目录
        client = chromadb.PersistentClient(path=".")
        for name in collections:
            try:
                col = client.get_collection(name)
                total = col.count()
            except Exception as e:
                _warn(f"集合 {name} 打开失败：{type(e).__name__}: {e}")
                continue
            for off in range(0, total, batch):
                try:
                    got = col.get(include=["documents", "metadatas"],
                                  limit=batch, offset=off)
                except Exception as e:
                    _warn(f"{name} 第 {off} 页读取失败：{type(e).__name__}: {e}")
                    continue
                for cid, doc, meta in zip(got["ids"], got["documents"], got["metadatas"]):
                    m = dict(meta or {})
                    entry = {
                        "id": cid,
                        "doc": doc or "",
                        "collection": name,
                        "category": m.get("category") or _default_category(name),
                        "source": m.get("source") or "",
                        "crowd": m.get("target_crowd") or m.get("crowd") or "",
                        "doc_level": m.get("doc_level") or "paragraph",
                    }
                    # 只透传存量里已经显式写过的策略字段；缺失就不造默认值，
                    # 交给写入守卫拒绝（新写入必须显式声明）。
                    if m.get("public_citation_eligible") is not None:
                        entry["public_citation_eligible"] = m["public_citation_eligible"]
                    if str(m.get("provenance_type") or "").strip():
                        entry["provenance_type"] = m["provenance_type"]
                    out.append(entry)
    finally:
        os.chdir(prev_cwd)          # 无论成败都恢复
    return out


def _warn(msg: str) -> None:
    import logging
    logging.getLogger(__name__).warning(msg)


def _default_category(collection: str) -> str:
    return {
        "kb_food": "food_knowledge",
        "kb_guide": "dietary_guideline",
        "kb_crowd": "crowd_specific",
        "kb_literature": "evidence",
    }.get(collection, "dietary_guideline")


def existing_signatures(limit: int = 4000) -> List[set]:
    """当前库的文本签名（用于跨库去重）。"""
    try:
        from vector.retriever import retriever
        sigs: List[set] = []
        for name in ("kb_guide", "kb_crowd", "kb_literature", "kb_food"):
            col = retriever.collections.get(name)
            if col is None:
                continue
            got = col.get(include=["documents"], limit=limit)
            sigs.extend(text_signature(d) for d in (got.get("documents") or []))
        return sigs
    except Exception:
        return []
