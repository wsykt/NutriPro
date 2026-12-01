# -*- coding: utf-8 -*-
"""检索索引的启动预热与就绪状态（P05 收口，见 docs/282）。

解决两个已实测的问题（`test_results/p05_index_stability_20261117/`）：

1. **冷启动回放窗口**：`kb_templates` 等有未落盘 WAL 向量的集合，在进程启动后
   约 2 秒内的第一条查询会拿到不同 top-1（0.461401 / 0.446969，10 次里 4 次）。
   本模块在启动阶段先跑一次查询把回放跑完，再对外承诺就绪。
2. **就绪看不出索引不可用**：非 ASCII 路径下 4 个持久集合必然
   `Error loading hnsw index`，但旧的 `/health` 永远返回 `ok`。
   本模块逐集合 `count()` + `query()`，把失败集合暴露到 `/ready`。

约束（与 docs/282 一致）：
- **不以段文件 sha 作健康判据**：WAL-only 集合每次打开都重写段文件，sha 永不收敛。
- **只读**：分类只 `sqlite3` 只读打开 + `os.path.exists`；预热只 `query`，不写。
- **不改变"结果为空"与"取不到"的语义**：检索状态仍由
  `services/retrieval_contract` + `vector/retriever.search` 的 diagnostics 决定，
  本模块只提供索引层就绪信号，不参与候选合并。

回退：把 `INDEX_WARMUP_ENABLED=false` 即关闭预热；`INDEX_REQUIRE_ALL_COLLECTIONS=false`
可把"任一集合失败"从 503 降级为 degraded。
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from config.settings import settings
from utils.log_config import get_logger

_logger = get_logger("index_readiness")

# 运行时真正参与检索的集合（与 vector/retriever.py 的 COLLECTION_DEFS 对齐）
ACTIVE_COLLECTIONS = ("kb_food", "kb_guide", "kb_crowd", "kb_literature", "kb_templates")
# 同库存在但不参与运行时检索的集合，也一并报告（P05 证明它们同属持久索引）
REPORTED_COLLECTIONS = ACTIVE_COLLECTIONS + ("kb_staging", "kb_v5")

STATUS_PENDING = "pending"
STATUS_WARMING = "warming"
STATUS_OK = "ok"
STATUS_DEGRADED = "degraded"
STATUS_FAILED = "failed"
# 预热过程自身异常（不是某个集合加载失败），无法给出可信结论 → 不就绪
STATUS_UNKNOWN = "unknown"

_HNSW_HINT = "持久索引段无法加载（Chroma: Error loading hnsw index）。docs/282 已证此故障在非 ASCII 路径下必现。"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def classify_chroma(chroma_path: str) -> Dict[str, Any]:
    """只读判定每个集合是"持久索引"还是"WAL-only"，并统计未落盘向量。

    判据（docs/282 §2）：向量段有 `max_seq_id` 行 **且** 段目录里有
    `index_metadata.pickle`。两者同时成立才算持久索引；只看 `max_seq_id`
    会把仍靠 WAL 回放的集合误判成可用索引。

    失败（文件被占用、schema 不符）时返回 `{"error": ...}`，调用方应把分类
    视为"unknown"而不是"健康"。
    """
    db = os.path.join(chroma_path, "chroma.sqlite3")
    if not os.path.exists(db):
        return {"error": "chroma.sqlite3 不存在: %s" % db, "collections": {}}
    uri = "file:%s?mode=ro" % db.replace("\\", "/")
    try:
        conn = sqlite3.connect(uri, uri=True)
    except Exception as exc:  # pragma: no cover - 环境相关
        return {"error": "%s: %s" % (type(exc).__name__, exc), "collections": {}}
    try:
        seg_rows = list(conn.execute("select id, type, collection from segments"))
        segs_by_collection: Dict[str, List[str]] = {}
        seg_type: Dict[str, str] = {}
        for sid, typ, cid in seg_rows:
            segs_by_collection.setdefault(cid, []).append(sid)
            seg_type[sid] = typ or ""
        max_seq = {sid: seq for sid, seq in conn.execute("select segment_id, seq_id from max_seq_id")}
        queue = {
            topic: (total, lo, hi)
            for topic, total, lo, hi in conn.execute(
                "select topic, count(*), min(seq_id), max(seq_id) from embeddings_queue group by topic")
        }
        counts = {
            sid: n for sid, n in conn.execute("select segment_id, count(*) from embeddings group by segment_id")
        }
        out: Dict[str, Any] = {"path": chroma_path, "path_ascii": chroma_path.isascii(), "collections": {}}
        for name, cid in conn.execute("select name, id from collections"):
            if name not in REPORTED_COLLECTIONS:
                continue
            segs = segs_by_collection.get(cid, [])
            vsegs = [s for s in segs if "hnsw" in seg_type.get(s, "")]
            msegs = [s for s in segs if "hnsw" not in seg_type.get(s, "")]
            pickle_present = {s: os.path.exists(os.path.join(chroma_path, s, "index_metadata.pickle")) for s in vsegs}
            persistent = bool(vsegs) and all(max_seq.get(s) is not None and pickle_present.get(s) for s in vsegs)
            vector_floor = max((max_seq[s] for s in vsegs if s in max_seq), default=None)
            topic = "persistent://default/default/%s" % cid
            backlog = 0
            if topic in queue:
                total, lo, hi = queue[topic]
                floor = vector_floor if vector_floor is not None else -1
                for (vec,) in conn.execute(
                        "select vector from embeddings_queue where topic=? and seq_id>?", (topic, floor)):
                    if vec is not None and len(vec) > 0:
                        backlog += 1
            out["collections"][name] = {
                "active": name in ACTIVE_COLLECTIONS,
                "classification": "persistent" if persistent else "wal_only",
                "persistent": persistent,
                "max_seq_id": vector_floor,
                "index_metadata_pickle": any(pickle_present.values()),
                "wal_vector_backlog": backlog,
                "rows": sum(counts.get(s, 0) for s in msegs),
            }
        return out
    except Exception as exc:  # pragma: no cover - schema 不符
        return {"error": "%s: %s" % (type(exc).__name__, exc), "collections": {}}
    finally:
        conn.close()


def decide_status(collections: Dict[str, Any], require_all: bool) -> Dict[str, Any]:
    """由逐集合结果推导整体状态。纯函数，便于测试。

    - 任一 **活跃** 集合加载失败且 `require_all` → `failed`（就绪返回 503）
    - 存在失败但不强制 / 有预热不稳定 → `degraded`（可服务，但明确标注）
    - 否则 `ok`
    """
    active_failed = [n for n, v in collections.items() if v.get("active") and not v.get("loaded")]
    inactive_failed = [n for n, v in collections.items() if not v.get("active") and not v.get("loaded")]
    unstable = [n for n, v in collections.items() if v.get("active") and v.get("warmup") == "unstable"]
    runtime = [n for n, v in collections.items() if v.get("runtime_error")]
    if active_failed and require_all:
        return {"status": STATUS_FAILED, "ready": False,
                "failed": active_failed, "degraded": [], "unstable": unstable}
    degraded = active_failed + unstable + runtime
    if degraded or inactive_failed:
        return {"status": STATUS_DEGRADED, "ready": True,
                "failed": active_failed, "degraded": sorted(set(degraded)), "unstable": unstable}
    return {"status": STATUS_OK, "ready": True, "failed": [], "degraded": [], "unstable": []}


class IndexReadiness:
    """进程级索引就绪状态（单例）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._status = STATUS_PENDING
        self._ready = False
        self._collections: Dict[str, Dict[str, Any]] = {}
        self._classification: Dict[str, Any] = {}
        self._warmup: Dict[str, Any] = {"ran": False}
        self._runtime_errors: Dict[str, Dict[str, Any]] = {}
        self._last_error: Optional[str] = None
        self._started_at: Optional[str] = None
        self._finished_at: Optional[str] = None

    # ---------------- 启动预热 ----------------

    def warmup(self, retriever) -> Dict[str, Any]:
        """启动阶段执行一次：逐集合加载检查 + 回放预热。

        顺序刻意固定：先分类（只读）→ 再连 `count()` / `query()`。
        分类失败不影响加载检查，只是没有 persistent/wal_only 标签。
        """
        started = time.time()
        with self._lock:
            self._status = STATUS_WARMING
            self._started_at = _now()

        settle = max(0.0, float(getattr(settings, "INDEX_WARMUP_SETTLE_SECONDS", 2.0)))
        timeout = max(1.0, float(getattr(settings, "INDEX_WARMUP_TIMEOUT_SECONDS", 20.0)))
        enabled = bool(getattr(settings, "INDEX_WARMUP_ENABLED", True))

        self._classification = classify_chroma(settings.CHROMA_DB_PATH)
        classified = self._classification.get("collections", {})
        if self._classification.get("error"):
            _logger.warning(f"索引分类失败（按 unknown 处理）: {self._classification['error']}")

        collections = self._probe_and_warm(retriever, classified, settle, timeout, enabled)

        require_all = bool(getattr(settings, "INDEX_REQUIRE_ALL_COLLECTIONS", True))
        decision = decide_status(collections, require_all)
        with self._lock:
            self._collections = collections
            self._status = decision["status"]
            self._ready = decision["ready"]
            self._finished_at = _now()
            if decision["status"] == STATUS_FAILED:
                self._last_error = "索引未就绪: %s" % ", ".join(decision["failed"])
            self._warmup = {
                "ran": True,
                "enabled": enabled,
                "settle_seconds": settle,
                "timeout_seconds": timeout,
                "duration_ms": int((time.time() - started) * 1000),
                "started_at": self._started_at,
                "finished_at": self._finished_at,
                "warmed": [n for n, v in collections.items() if v.get("warmup") == "stable"],
                "unstable": decision["unstable"],
                "skipped": [n for n, v in collections.items() if v.get("warmup") == "skipped"],
            }

        if decision["status"] == STATUS_FAILED:
            _logger.error(f"索引硬故障，就绪检查将返回 503: 失败集合={decision['failed']}")
            for n in decision["failed"]:
                _logger.error(f"  [{n}] {collections[n].get('error')}")
            if getattr(settings, "INDEX_READINESS_FAIL_FAST", False):
                raise RuntimeError(self._last_error)
        elif decision["status"] == STATUS_DEGRADED:
            _logger.warning(f"索引降级运行: {decision['degraded']}")
        else:
            _logger.info(
                f"索引预热完成: {len(collections)} 个集合，{self._warmup['duration_ms']} ms")
        return self.get_state()

    def _probe_and_warm(self, retriever, classified, settle, timeout, enabled) -> Dict[str, Dict[str, Any]]:
        collections = getattr(retriever, "collections", None) or {}
        names = [n for n in REPORTED_COLLECTIONS if n in collections] or list(collections)
        result: Dict[str, Dict[str, Any]] = {}
        loaded_cache: Dict[str, Any] = {}

        # 1) 加载检查：count() 是硬故障最早暴露的地方（非 ASCII 路径在此抛错）
        for name in names:
            cls = classified.get(name, {})
            entry: Dict[str, Any] = {
                "active": name in ACTIVE_COLLECTIONS,
                "classification": cls.get("classification", "unknown"),
                "persistent": bool(cls.get("persistent", False)),
                "max_seq_id": cls.get("max_seq_id"),
                "wal_vector_backlog": cls.get("wal_vector_backlog"),
                "loaded": False,
                "count": None,
                "error": None,
                "warmup": "skipped",
            }
            try:
                col = collections[name]
                entry["count"] = int(col.count())
                entry["loaded"] = True
                loaded_cache[name] = col
            except Exception as exc:
                entry["error"] = ("%s: %s" % (type(exc).__name__, str(exc)[:400])).strip()
                if "hnsw index" in str(exc).lower():
                    entry["error"] = "%s | %s" % (entry["error"], _HNSW_HINT)
                _logger.error(f"集合加载失败 [{name}]: {entry['error']}")
            result[name] = entry

        if not enabled:
            return result

        # 2) 等回放窗口过去：P05 实测 2 秒后 5/5 稳定
        if settle:
            time.sleep(settle)

        # 3) 预热：每个已加载集合至少查一次；有 WAL backlog 的要求连续两次 top-1 一致
        deadline = time.time() + timeout
        for name, col in loaded_cache.items():
            entry = result[name]
            need_stable = (entry.get("wal_vector_backlog") or 0) > 0
            try:
                probe = col.get(limit=1, include=["embeddings"])
                vecs = probe.get("embeddings")
                if vecs is None or len(vecs) == 0:
                    entry["warmup"] = "empty"
                    continue
                vec = vecs[0]
                prev = None
                attempts = 0
                while True:
                    attempts += 1
                    res = col.query(query_embeddings=[vec], n_results=1, include=["distances"])
                    ids = (res.get("ids") or [[]])[0]
                    top = ids[0] if ids else None
                    if not need_stable or (prev is not None and top == prev):
                        entry["warmup"] = "stable"
                        entry["warmup_attempts"] = attempts
                        break
                    prev = top
                    if time.time() >= deadline:
                        entry["warmup"] = "unstable"
                        entry["warmup_attempts"] = attempts
                        _logger.warning(f"预热超时仍不稳定 [{name}]（{attempts} 次）")
                        break
                    time.sleep(0.25)
            except Exception as exc:
                entry["warmup"] = "error"
                entry["warmup_error"] = "%s: %s" % (type(exc).__name__, str(exc)[:300])
                _logger.error(f"预热查询失败 [{name}]: {entry['warmup_error']}")
        return result

    # ---------------- 运行时 ----------------

    def record_runtime_error(self, collection: str, error: str) -> None:
        """检索过程中某集合失败时登记，下一次 `/ready` 立即反映。"""
        with self._lock:
            self._runtime_errors[collection] = {"error": str(error)[:400], "at": _now()}

    def clear_runtime_error(self, collection: str) -> None:
        """某集合恢复可查后撤销失败登记。

        没有这一步，一次瞬时失败会让 `/ready` 永久停在 degraded ——
        就绪信号必须反映**当前**状态，而不是历史最大故障。
        """
        with self._lock:
            self._runtime_errors.pop(collection, None)

    def mark_warmup_failed(self, error: str) -> None:
        """预热自身异常：没有可信结论时按 unknown 处理，绝不默认就绪。"""
        with self._lock:
            self._status = STATUS_UNKNOWN
            self._ready = False
            self._last_error = str(error)[:400]
            self._finished_at = _now()

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            collections = {
                name: dict(info, runtime_error=self._runtime_errors.get(name))
                for name, info in self._collections.items()
            }
            # 运行时才暴露错误的集合可能不在启动快照里（启动时它还没被查询到），
            # 也必须出现在就绪结果中 —— 否则失败被静默丢弃。
            for name, err in self._runtime_errors.items():
                entry = collections.setdefault(name, {
                    "active": name in ACTIVE_COLLECTIONS,
                    "classification": "unknown",
                    "persistent": None,
                    "loaded": True,
                    "count": None,
                    "error": None,
                    "warmup": "skipped",
                })
                entry["runtime_error"] = err
            decision = decide_status(collections, bool(getattr(settings, "INDEX_REQUIRE_ALL_COLLECTIONS", True)))
            status = decision["status"]
            if self._status in (STATUS_PENDING, STATUS_WARMING, STATUS_UNKNOWN):
                status = self._status
            ready = decision["ready"] and self._status not in (
                STATUS_PENDING, STATUS_WARMING, STATUS_UNKNOWN)
            return {
                "status": status,
                "ready": ready,
                "chroma_path": settings.CHROMA_DB_PATH,
                "path_ascii": bool(self._classification.get("path_ascii", str(settings.CHROMA_DB_PATH).isascii())),
                "classify_error": self._classification.get("error"),
                "warmup": dict(self._warmup),
                "collections": collections,
                "failed_collections": decision["failed"],
                "degraded_collections": decision["degraded"],
                "unstable_collections": decision["unstable"],
                "error": self._last_error,
            }

    def http_status(self) -> int:
        return 200 if self.get_state()["ready"] else 503

    def reset(self) -> None:
        """测试/重跑用：清空状态。"""
        with self._lock:
            self._status = STATUS_PENDING
            self._ready = False
            self._collections = {}
            self._classification = {}
            self._warmup = {"ran": False}
            self._runtime_errors = {}
            self._last_error = None
            self._started_at = None
            self._finished_at = None


index_readiness = IndexReadiness()
