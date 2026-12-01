# -*- coding: utf-8 -*-
"""入库（校验 → 幂等 → 重建关键词索引）。

两条落库路径：
- **直入正式集合**：``target=None``，条目按 ``collection`` 字段进对应集合；
- **进暂存区**：``target="kb_staging"``，先攒着，评测通过再 promote。

暂存区的意义：知识库是**线上检索的数据源**，新条目未经评测直接进正式集合，
等于让模型拿"没验证过的知识"回答用户。暂存区把"写入"与"生效"分开。

幂等：按 id 判断，已存在则跳过（与 fill_knowledge_v2 同口径），
所以脚本可以反复跑，不会产生重复条目。
"""

import time
from typing import Any, Dict, List, Optional, Tuple

from kb_forge.guard import validate

# 正式集合白名单（暂存条目只能提升到这些集合，不能凭空创建新集合）
KNOWLEDGE_TARGETS = ("kb_guide", "kb_crowd", "kb_literature", "kb_food")

# 写入必填的策略字段。
# 读取侧对缺字段有历史"默认放行"行为（见 services/knowledge_policy.py），
# 那是为存量数据留的兼容口子；写入侧不能再用同一个口子 —— 新写入/更新
# 必须显式声明，否则"忘记标"会被静默当成"可以公开引用"。
POLICY_FIELDS = ("public_citation_eligible", "provenance_type")


def missing_policy_fields(record: Optional[Dict[str, Any]]) -> List[str]:
    """返回缺失的写入必填策略字段（空列表 = 合规）。"""
    data = record or {}
    missing = []
    if data.get("public_citation_eligible") is None:
        missing.append("public_citation_eligible")
    if not str(data.get("provenance_type") or "").strip():
        missing.append("provenance_type")
    return missing


def validate_entries(entries: List[Dict[str, Any]], validator=None
                     ) -> Tuple[List[Dict], List[Tuple[str, str]]]:
    """校验全部条目；返回 ``(通过, [(id, 原因)])``。

    ``validator`` 可注入：新生成条目用严格守卫（数字溯源），
    旧库迁移用 ``kb_forge.migrate.validate_legacy``（轻校验）。
    """
    validate_one = validator or validate
    ok, rejected = [], []
    for e in entries:
        problems = validate_one(e)
        if problems:
            rejected.append((str(e.get("id") or "?"), "；".join(problems)))
        else:
            ok.append(e)
    return ok, rejected


def ensure_collection(retriever, name: str):
    """确保目标集合存在（与 retriever 的建集合口径一致：BGE 嵌入 + cosine）。

    口径必须一致：嵌入函数不同 → 向量空间不同 → 检索结果无意义且不报错。
    """
    if name in retriever.collections:
        return retriever.collections[name]
    from vector.retriever import BGEEmbeddingFunction
    col = retriever.client.get_or_create_collection(
        name,
        embedding_function=BGEEmbeddingFunction(),
        metadata={"hnsw:space": "cosine"},
    )
    retriever.collections[name] = col
    return col


def _meta(entry: Dict[str, Any], staged: bool) -> Dict[str, Any]:
    missing = missing_policy_fields(entry)
    if missing:
        raise ValueError("missing_policy_fields:" + ",".join(missing))
    meta: Dict[str, Any] = {
        "category": entry.get("category") or "",
        "source": entry.get("source") or "",
        "public_citation_eligible": entry["public_citation_eligible"],
        "provenance_type": str(entry["provenance_type"]).strip(),
        "ingest_time": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    # 人群字段：kb_crowd 用 target_crowd，其余用 crowd（历史口径不同，两者都写）
    if entry.get("crowd"):
        meta["target_crowd"] = entry["crowd"]
        meta["crowd"] = entry["crowd"]
    if entry.get("source_text"):
        meta["source_text"] = str(entry["source_text"])[:600]
    # 食物形态标记：default = 用户说"菠菜"时该答的那个；processed = 脱水/特殊品种。
    # 检索后重排用它把默认形态顶到前面（见 services/knowledge_router.py）。
    if entry.get("food_form"):
        meta["food_form"] = entry["food_form"]
    if staged:
        meta["status"] = "draft"
        meta["staged_at"] = meta["ingest_time"]
        # 记住原目标集合 —— promote 时据此放回正确集合（否则只知是草稿不知归处）
        meta["collection"] = entry.get("collection") or ""
    return meta


def ingest(entries: List[Dict[str, Any]], *,
           target: Optional[str] = None,
           dry_run: bool = False,
           validator=None) -> Dict[str, Any]:
    """写入条目。

    ``target`` 非空时全部写入该集合（如 ``kb_staging``），否则按条目的
    ``collection`` 字段分流。
    """
    ok, rejected = validate_entries(entries, validator=validator)
    # 写入守卫：缺 public_citation_eligible / provenance_type 的条目不落库。
    # 不能把"没写"当成"默认可以公开引用" —— 这正是历史缺字段放行问题的来源。
    guarded: List[Dict[str, Any]] = []
    for entry in ok:
        missing = missing_policy_fields(entry)
        if missing:
            rejected.append((str(entry.get("id") or "?"),
                             "missing_policy_fields:" + ",".join(missing)))
        else:
            guarded.append(entry)
    ok = guarded
    result: Dict[str, Any] = {
        "validated": len(ok), "rejected": len(rejected),
        "rejected_detail": rejected, "written": 0, "skipped_existing": 0,
        "by_collection": {},
    }
    if not ok:
        return result

    if dry_run:
        result["written"] = 0
        result["dry_run"] = True
        for e in ok:
            col = target or e.get("collection") or "?"
            result["by_collection"][col] = result["by_collection"].get(col, 0) + 1
        return result

    from vector.retriever import retriever

    # 幂等：跨集合收集已有 id
    existing = set()
    for name, col in retriever.collections.items():
        try:
            existing |= set(col.get(include=[])["ids"] or [])
        except Exception:
            pass

    by_col: Dict[str, List[Dict[str, Any]]] = {}
    for e in ok:
        if e["id"] in existing:
            result["skipped_existing"] += 1
            continue
        col = target or e.get("collection") or ""
        if not col:
            rejected.append((e["id"], "缺少 collection 字段"))
            continue
        by_col.setdefault(col, []).append(e)

    # 分块写入（每批 100）：一次性 upsert 上千条会让进程在向量化时内存峰值被杀
    # （2026-10-17 实测：1589 条单次 upsert，日志停在 "Loading weights" 后直接退出）
    BATCH = 50
    for col, items in by_col.items():
        ensure_collection(retriever, col)
        written = 0
        for start in range(0, len(items), BATCH):
            chunk = items[start:start + BATCH]
            try:
                retriever.collections[col].upsert(
                    ids=[i["id"] for i in chunk],
                    documents=[i["doc"] for i in chunk],
                    metadatas=[_meta(i, staged=bool(target)) for i in chunk],
                )
                written += len(chunk)
                del chunk
                import gc
                gc.collect()        # 批间显式回收：向量化临时对象不释放会累积到 OOM
                print(f"  [{col}] {start}/{len(items)}", flush=True)
            except Exception as e:
                result.setdefault("chunk_errors", []).append(
                    f"{col}@{start}: {type(e).__name__}: {str(e)[:120]}")
        result["written"] += written
        result["by_collection"][col] = written

    if result["written"]:
        try:
            retriever._build_bm25_index()   # 新内容立即进关键词通道
        except Exception as e:
            result["bm25_rebuild_error"] = f"{type(e).__name__}: {e}"
    return result


def promote(staging_ids: List[str], *, dry_run: bool = False,
            reviewed: bool = False) -> Dict[str, Any]:
    """把暂存区条目提升到正式集合（按条目原 collection 字段）。

    审核校验（2026-10-26，S1.3）
    ---------------------------
    原来这里**只检查 collection 白名单，完全不看审核状态** —— 任何 draft 条目
    只要知道 id 就能 `--promote` 进线上检索集合。而 staging 里写入的条目
    status 恒为 `draft`（见 `_meta`），所以「评测通过再提升」实际只是人工约定，
    没有任何技术约束。

    现在的口径：
    - `reviewed=False`（默认）：只允许 `review_status`/`status` 为 `approved`
      的条目提升，其余进 `blocked` 并给出原因。函数层默认就是安全的，
      其他调用方即使不走 CLI 也绕不过去。
    - `reviewed=True`：调用方显式声明"这批已人工审定"，跳过状态检查。
      只有 `scripts/kb_forge.py --i-have-reviewed` 会传这个值。
    """
    from vector.retriever import retriever
    out: Dict[str, Any] = {"promoted": 0, "missing": [], "blocked": [], "by_collection": {}}
    # 暂存区不在 COLLECTION_DEFS 里，需直接从 client 取
    try:
        # 不要传 embedding_function=None：新版 chroma 会因此取不到集合
        staging = retriever.client.get_collection("kb_staging")
    except Exception:
        out["error"] = "kb_staging 不存在（尚无暂存条目）"
        return out

    got = staging.get(ids=staging_ids, include=["documents", "metadatas"])
    docs = got.get("documents") or []
    metas = got.get("metadatas") or []
    ids = got.get("ids") or []

    by_col: Dict[str, List[Tuple[str, str, dict]]] = {}
    for cid, doc, meta in zip(ids, docs, metas):
        meta = dict(meta or {})
        status = str(meta.get("review_status") or meta.get("status") or "").strip().lower()
        if not reviewed and status != "approved":
            out["blocked"].append(
                (cid, f"审核状态为 {status or '未标记'}，不是 approved；"
                      f"如已人工审定请用 --i-have-reviewed 显式确认"))
            continue
        col = meta.pop("collection", None) or meta.pop("target_collection", None)
        if not col or col == "kb_staging" or col not in KNOWLEDGE_TARGETS:
            out["missing"].append(cid)
            continue
        # 提升也是一次写入：存量暂存条目若缺策略字段，先拦住并要求补标，
        # 而不是把它原样搬进正式集合（读取侧的历史兼容不适用于写入侧）。
        missing = missing_policy_fields(meta)
        if missing:
            out["blocked"].append(
                (cid, "缺少写入必填策略字段 " + ",".join(missing)
                      + "；存量读取兼容，但禁止写入，请先补标后重试"))
            continue
        meta.pop("status", None)
        meta.pop("staged_at", None)
        meta["promoted_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        by_col.setdefault(col, []).append((cid, doc, meta))

    if dry_run:
        out["by_collection"] = {k: len(v) for k, v in by_col.items()}
        return out

    for col, items in by_col.items():
        ensure_collection(retriever, col)
        retriever.collections[col].upsert(
            ids=[i[0] for i in items],
            documents=[i[1] for i in items],
            metadatas=[i[2] for i in items],
        )
        out["promoted"] += len(items)
        out["by_collection"][col] = len(items)
    if out["promoted"]:
        try:
            retriever._build_bm25_index()
        except Exception:
            pass
    return out
