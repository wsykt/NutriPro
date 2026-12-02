# -*- coding: utf-8 -*-
"""中文别名索引构建与校验（docs/344、docs/347）。

设计边界
--------
- 别名集合只是 *检索索引*，不是知识副本：metadata 必须能指回原文
  ``_alias_target_collection`` / ``_alias_target_id``；
- 精排可以读别名文本，但引用/发布/撤回仍以原文为准；
- 别名文本不允许携带原文没有的数字（防止把 100g 表值扩写成别的数值）；
- 别名文本不允许原样复制整段 query（避免"把题面写进索引"的假命中）。

本模块不连 Chroma、不读正式库，输入输出都是普通 dict/list，便于在合并前
离线跑 4 段 / 8 别名演练和回退核对。
"""
from __future__ import annotations

import json
import re
from typing import Dict, Iterable, List, Optional, Tuple

NUMBER_RE = re.compile(r"(?<![A-Za-z])[-+]?\d+(?:\.\d+)?")
CJK_RE = re.compile(r"[\u3400-\u9fff]")
MAX_ALIAS_CHARS = 600


def _numbers(text: str) -> set:
    return {m.group(0) for m in NUMBER_RE.finditer(text or "")}


def _longest_common_substring(a: str, b: str) -> str:
    """返回 a、b 的最长公共子串（仅用于 alias 与 query 的复制检测）。"""
    if not a or not b:
        return ""
    prev = [0] * (len(b) + 1)
    best_len, best_end = 0, 0
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        ai = a[i - 1]
        for j in range(1, len(b) + 1):
            if ai == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best_len:
                    best_len, best_end = cur[j], i
        prev = cur
    return a[best_end - best_len:best_end]


def validate_alias_text(alias_text: str, source_text: str,
                        query: Optional[str] = None) -> Dict:
    """别名文本准入检查；返回可直接写进演练报告的 dict。"""
    reasons: List[str] = []
    text = str(alias_text or "").strip()
    source = str(source_text or "")
    if not text:
        reasons.append("empty_alias_text")
    if len(text) > MAX_ALIAS_CHARS:
        reasons.append(f"alias_too_long:{len(text)}>{MAX_ALIAS_CHARS}")
    extra_numbers = sorted(_numbers(text) - _numbers(source))
    if extra_numbers:
        reasons.append("numbers_not_in_source:" + ",".join(extra_numbers))
    if not CJK_RE.search(text):
        reasons.append("no_cjk_terms")
    copy_ratio = 0.0
    if query:
        common = _longest_common_substring(text, str(query))
        copy_ratio = len(common) / max(1, len(str(query)))
        if str(query).strip() and str(query).strip() in text:
            reasons.append("query_copied_verbatim")
        elif len(common) >= 12 and copy_ratio > 0.8:
            reasons.append(f"query_overlap_too_high:{copy_ratio:.2f}")
    return {
        "ok": not reasons,
        "reasons": reasons,
        "extra_numbers": extra_numbers,
        "query_copy_ratio": round(copy_ratio, 4),
    }


def build_alias_documents(rows: Iterable[Dict], alias_map: Dict[str, Dict]) -> Dict:
    """把原文行 + 别名计划转换成待写入别名集合的文档。

    rows: [{id, collection, text, metadata}]
    alias_map: {target_id: {"alias_terms": [...], "index_text": "...",
                            "alias_group": "...", "source_version": "..."}}
    """
    docs, rejected = [], []
    for row in rows:
        target_id = str(row.get("id"))
        cfg = alias_map.get(target_id)
        if not cfg:
            continue
        terms = [str(t).strip() for t in (cfg.get("alias_terms") or []) if str(t).strip()]
        index_text = str(cfg.get("index_text") or "").strip()
        if not index_text:
            index_text = "；".join(terms)
        check = validate_alias_text(index_text, row.get("text", ""), cfg.get("query"))
        if not check["ok"]:
            rejected.append({"target_id": target_id, "check": check})
            continue
        metadata = {
            "_alias_target_collection": row.get("collection"),
            "_alias_target_id": target_id,
            "alias_group": cfg.get("alias_group") or target_id,
            "alias_terms": terms,
            "source_version": cfg.get("source_version") or "",
            "created_by": cfg.get("created_by", "alias-builder"),
        }
        # Chroma 1.5.9 不接受空 list metadata；没有数字就不写这个键。
        numbers = sorted(_numbers(index_text))
        if numbers:
            metadata["numeric_tokens"] = numbers
        docs.append({
            "id": f"alias_{row.get('collection')}_{target_id}",
            "document": index_text,
            "metadata": metadata,
        })
    return {"documents": docs, "rejected": rejected,
            "accepted": len(docs), "rejected_count": len(rejected)}


def plan_merge(segments: List[Dict], alias_groups: List[Dict],
               family_cap: int = 2) -> Dict:
    """生成 4 段 / 8 别名演练的合并与回退步骤（不执行写入）。

    segments: [{"name": "seg1", "collection": "kb_alias_x", "ids": [...]}]
    alias_groups: [{"group": "g1", "targets": ["id1", ...]}]，建议 8 组。
    """
    problems = []
    if len(segments) != 4:
        problems.append(f"segment_count={len(segments)}!=4")
    if len(alias_groups) != 8:
        problems.append(f"alias_group_count={len(alias_groups)}!=8")
    target_ids = [str(t) for g in alias_groups for t in (g.get("targets") or [])]
    if len(target_ids) != len(set(target_ids)):
        problems.append("duplicate_alias_target")
    for seg in segments:
        if not seg.get("collection") or not str(seg.get("collection")).startswith("kb_alias"):
            problems.append(f"bad_alias_collection:{seg.get('collection')}")
        if not seg.get("ids"):
            problems.append(f"empty_segment:{seg.get('name')}")
    return {
        "ok": not problems,
        "problems": problems,
        "family_cap": int(family_cap),
        "segments": [{"name": s.get("name"), "collection": s.get("collection"),
                      "ids": list(s.get("ids") or [])} for s in segments],
        "alias_groups": alias_groups,
        "merge_steps": [
            "先建 4 个 kb_alias_* 集合，逐段写别名文档并记录 accepted/rejected",
            "每段校验：_alias_target_* 可回查、数字不越界、query 不原样复制",
            "四段并行检索改为显式传 alias_collections，精排 rerank_text=alias",
            "引用输出前按原记录治理过滤；同族开关 family_policy={'cap': N} 仅后移",
        ],
        "gates": [
            "alias_resolved + alias_unresolved == alias_hits",
            "原文引用 id/collection 与合并前一致",
            "撤回源后别名命中必须变成 unavailable，不得继续引用",
            f"同族前 {family_cap} 条保持原相对顺序",
        ],
        "rollback": [
            "删除 4 个 kb_alias_* 集合即可；原集合与原文零写入",
            "恢复 hybrid_retrieve 调用参数（不传 alias_collections / rerank_text / family_policy）",
            "重跑同一 query 对比 original_document 与引用 locator",
        ],
    }


def save_plan(path: str, plan: Dict) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(plan, fh, ensure_ascii=False, indent=2)
