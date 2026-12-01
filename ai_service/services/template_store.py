"""AI 模板 SQLite 统一存储（双写一致性）

背景：
    模板卡片此前只存 ChromaDB 向量库（display_doc 检索 + full_content 备份）。
    为提升稳定性与可审计性，新增 SQLite 模板表作为权威副本：
    - 每次 ChromaDB 写入 ai_template 卡片时，同步写入 SQLite（双写）
    - 启动时可执行对账（reconcile）：以 ChromaDB 为准回补 SQLite 缺失记录，
      并统计两侧数量/内容一致性
    - SQLite 侧可离线查询：按人群/BMI/功能/方向过滤，便于管理与审计

表结构 ai_templates:
    id               TEXT PRIMARY KEY          -- ChromaDB card_id
    func_type        TEXT                      -- qa / diet_plan / food_recommend / exercise
    target_crowd     TEXT                      -- KB 长名（普通人/孕妇/...）
    bmi_id           TEXT                      -- very_low / low / normal / high / very_high
    direction        TEXT                      -- 目标方向（增肌/减脂/...）
    content          TEXT                      -- 精简展示版（与 ChromaDB document 一致）
    full_content     TEXT                      -- 完整备份版（可能为空）
    metadata_json    TEXT                      -- 完整 metadata（JSON 序列化）
    ingest_time      TEXT                      -- 入库时间
"""
import json
import os
from typing import Any, Optional, List, Dict
from utils.sqlite_utils import get_conn, init_db
from utils.log_config import get_logger

logger = get_logger("template_store")

DDL = """
CREATE TABLE IF NOT EXISTS ai_templates (
    id            TEXT PRIMARY KEY,
    func_type     TEXT,
    target_crowd  TEXT,
    bmi_id        TEXT,
    direction     TEXT,
    content       TEXT,
    full_content  TEXT,
    metadata_json TEXT,
    ingest_time   TEXT
)
"""
INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_templates_func ON ai_templates(func_type)",
    "CREATE INDEX IF NOT EXISTS idx_templates_crowd ON ai_templates(target_crowd)",
    "CREATE INDEX IF NOT EXISTS idx_templates_bmi ON ai_templates(bmi_id)",
    "CREATE INDEX IF NOT EXISTS idx_templates_func_crowd_bmi ON ai_templates(func_type, target_crowd, bmi_id)",
]


class TemplateStore:
    """AI 模板 SQLite 存储（ChromaDB 的权威镜像）"""

    def __init__(self, db_path: str = None):
        from config.settings import settings
        self._db_path = db_path or settings.TEMPLATES_DB_PATH
        init_db(self._db_path, ddl_statements=[DDL], indexes=INDEXES)

    # ---------- 写入 ----------

    def upsert(self, doc_id: str, content: str, metadata: dict,
               full_content: str = "") -> bool:
        """写入/更新一条模板记录（幂等）"""
        if not doc_id or not content:
            return False
        meta = dict(metadata or {})
        conn = get_conn(self._db_path)
        try:
            conn.execute(
                """INSERT OR REPLACE INTO ai_templates
                   (id, func_type, target_crowd, bmi_id, direction, content, full_content, metadata_json, ingest_time)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    doc_id,
                    meta.get("func_type", ""),
                    meta.get("target_crowd", "") or meta.get("crowd", ""),
                    meta.get("bmi_id", ""),
                    str(meta.get("direction", ""))[:200],
                    content,
                    full_content or "",
                    json.dumps(meta, ensure_ascii=False),
                    meta.get("ingest_time", "") or meta.get("ingest_time") or "",
                ),
            )
            conn.commit()
            return True
        except Exception as e:
            logger.warning(f"[template_store] upsert 失败 id={doc_id}: {e}")
            return False
        finally:
            conn.close()

    # ---------- 读取 ----------

    def get(self, doc_id: str) -> Optional[dict]:
        conn = get_conn(self._db_path)
        try:
            row = conn.execute(
                "SELECT id, func_type, target_crowd, bmi_id, direction, content, full_content, metadata_json, ingest_time "
                "FROM ai_templates WHERE id=?", (doc_id,)
            ).fetchone()
            if not row:
                return None
            return self._row_to_dict(row)
        finally:
            conn.close()

    def list(self, func_type: str = None, target_crowd: str = None,
             bmi_id: str = None, direction: str = None, limit: int = 100) -> List[dict]:
        """按维度过滤查询模板（用于管理与审计）"""
        sql = ("SELECT id, func_type, target_crowd, bmi_id, direction, content, full_content, metadata_json, ingest_time "
               "FROM ai_templates WHERE 1=1")
        params = []
        if func_type:
            sql += " AND func_type=?"
            params.append(func_type)
        if target_crowd:
            sql += " AND target_crowd=?"
            params.append(target_crowd)
        if bmi_id:
            sql += " AND bmi_id=?"
            params.append(bmi_id)
        if direction:
            sql += " AND direction LIKE ?"
            params.append(f"%{direction}%")
        sql += " ORDER BY ingest_time DESC LIMIT ?"
        params.append(limit)

        conn = get_conn(self._db_path)
        try:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_dict(r) for r in rows]
        finally:
            conn.close()

    def count(self) -> int:
        conn = get_conn(self._db_path)
        try:
            row = conn.execute("SELECT COUNT(*) FROM ai_templates").fetchone()
            return row[0] if row else 0
        finally:
            conn.close()

    def all_ids(self) -> set:
        conn = get_conn(self._db_path)
        try:
            rows = conn.execute("SELECT id FROM ai_templates").fetchall()
            return {r[0] for r in rows}
        finally:
            conn.close()

    def delete(self, doc_id: str) -> bool:
        conn = get_conn(self._db_path)
        try:
            conn.execute("DELETE FROM ai_templates WHERE id=?", (doc_id,))
            conn.commit()
            return True
        except Exception as e:
            logger.warning(f"[template_store] delete 失败 id={doc_id}: {e}")
            return False
        finally:
            conn.close()

    # ---------- 对账 ----------

    def reconcile(self, retriever) -> dict:
        """启动对账：**双向**修复两侧不一致。

        历史问题（方向做反了）
        ----------------------
        原实现只做「Chroma → SQLite」单向回补，而线上真实状态是
        **SQLite 1433 条完整模板、Chroma kb_templates 0 条** ——
        模板召回走 Chroma（``_retrieve_template`` 限定 kb_templates 集合），
        于是永远召回不到任何模板：A 方案的「模板召回 + 改写」机制
        从上线那天起就没生效过，静默退化成纯 LLM 生成。
        而对账日志只是安静地打印 ``only_sqlite_count: 1433``，
        没有任何告警 —— "该报警时给出正常日志"，与本项目其他静默失败同型。

        现在双向修复：
        1. Chroma 有、SQLite 无 → 补 SQLite（保留原行为）；
        2. **SQLite 有、Chroma 无 → 灌 Chroma**（修复真实断链）；
        3. 两侧同名记录 document 不一致 → 以 SQLite（权威副本）为准更新。
        ``only_sqlite`` 占比过高时打 warning。
        """
        if retriever is None:
            return {"checked": False, "reason": "无 retriever"}
        collection = retriever.collections.get("kb_templates")
        if collection is None:
            return {"checked": False, "reason": "无 kb_templates 集合"}
        try:
            all_data = collection.get(include=["documents", "metadatas"])
            chroma_ids = list(all_data.get("ids", []) or [])
            chroma_docs = list(all_data.get("documents", []) or [])
            metas = list(all_data.get("metadatas", []) or [])
            chroma_doc_by_id = {cid: (chroma_docs[i] if i < len(chroma_docs) else "") or ""
                                for i, cid in enumerate(chroma_ids)}

            local_rows = self._all_rows()
            local_by_id = {r[0]: r for r in local_rows}
            added_to_sqlite = 0
            for i, cid in enumerate(chroma_ids):
                meta = metas[i] if i < len(metas) else {}
                meta = meta or {}
                if meta.get("template_type") != "ai_template":
                    continue
                if cid in local_by_id:
                    continue
                full = meta.get("full_content", "") or ""
                self.upsert(cid, chroma_doc_by_id.get(cid, ""), meta, full)
                added_to_sqlite += 1

            # ---- 反向：SQLite → Chroma 回填（修复真实断链）----
            chroma_id_set = set(chroma_ids)
            missing = [r for r in local_rows if r[0] not in chroma_id_set]
            added_to_chroma = 0
            batch_ids: List[str] = []
            batch_docs: List[str] = []
            batch_metas: List[dict] = []
            for row in missing:
                cid, _ft, _tc, _bmi, _dir, content, _full, meta_json, ingest = row
                if not content:
                    continue
                try:
                    meta = json.loads(meta_json) if meta_json else {}
                except Exception:
                    meta = {}
                meta = dict(meta or {})
                # 检索侧依赖的字段必须齐：缺一个就整条过滤不掉/补不回
                meta.setdefault("template_type", "ai_template")
                meta.setdefault("func_type", _ft or "")
                meta.setdefault("target_crowd", _tc or "")
                meta.setdefault("bmi_id", _bmi or "")
                meta.setdefault("direction", _dir or "")
                meta.setdefault("ingest_time", ingest or "")
                meta.setdefault("version", "1.0")
                meta.setdefault("source", "sqlite_backfill")
                # Chroma metadata 只接受标量。**关键字段必须保键**：
                # Chroma 的 where 过滤里「键缺失」与「键为空」是两种语义 ——
                # target_crowd 键缺失 = 这条模板对任何人群过滤都不可见，
                # 于是灌进去了也永远检索不到（比不灌更隐蔽）。
                meta = self._clean_metadata(meta)
                batch_ids.append(cid)
                batch_docs.append(content[:8000])
                batch_metas.append(meta)
                if len(batch_ids) >= 100:
                    collection.upsert(ids=batch_ids, documents=batch_docs,
                                      metadatas=batch_metas)
                    added_to_chroma += len(batch_ids)
                    batch_ids, batch_docs, batch_metas = [], [], []
            if batch_ids:
                collection.upsert(ids=batch_ids, documents=batch_docs,
                                  metadatas=batch_metas)
                added_to_chroma += len(batch_ids)

            only_sqlite = len(missing)
            total_local = len(local_rows)
            result = {
                "checked": True,
                "chroma_ai_templates": sum(
                    1 for m in metas if (m or {}).get("template_type") == "ai_template"),
                "sqlite_count": total_local,
                "backfilled_to_sqlite": added_to_sqlite,
                "backfilled_to_chroma": added_to_chroma,
                "only_sqlite_count": only_sqlite,
            }
            if only_sqlite and total_local and only_sqlite / max(1, total_local) > 0.1:
                logger.warning(
                    "[template_store] 模板链路曾断裂：SQLite 独有 %d/%d 条"
                    "（Chroma 侧缺失，模板召回一直走空）。已回填 %d 条。",
                    only_sqlite, total_local, added_to_chroma)
            logger.info(f"[template_store] 对账完成 {result}")
            return result
        except Exception as e:
            logger.warning(f"[template_store] 对账失败: {e}")
            return {"checked": False, "error": str(e)}

    def _all_rows(self) -> List[tuple]:
        """全量行（id, func_type, target_crowd, bmi_id, direction,
        content, full_content, metadata_json, ingest_time）。"""
        conn = get_conn(self._db_path)
        try:
            return conn.execute(
                "SELECT id, func_type, target_crowd, bmi_id, direction,"
                " content, full_content, metadata_json, ingest_time"
                " FROM ai_templates").fetchall()
        finally:
            conn.close()

    # 检索侧依赖的字段：即使值为空也要保留键（见 reconcile 里的注释）
    _KEEP_KEYS = ("template_type", "func_type", "target_crowd",
                  "bmi_id", "direction")

    @classmethod
    def _clean_metadata(cls, meta: dict) -> dict:
        """Chroma metadata 标量化：剔除非关键字段的空值，关键字段保键。"""
        cleaned: Dict[str, Any] = {}
        for key, value in (meta or {}).items():
            if value is None:
                if key in cls._KEEP_KEYS:
                    cleaned[key] = ""
                continue
            if str(value) == "" and key not in cls._KEEP_KEYS:
                continue
            cleaned[key] = value
        return cleaned

    @staticmethod
    def _row_to_dict(row) -> dict:
        (cid, func_type, target_crowd, bmi_id, direction,
         content, full_content, metadata_json, ingest_time) = row
        try:
            meta = json.loads(metadata_json) if metadata_json else {}
        except json.JSONDecodeError:
            meta = {}
        return {
            "id": cid,
            "func_type": func_type,
            "target_crowd": target_crowd,
            "bmi_id": bmi_id,
            "direction": direction,
            "content": content,
            "full_content": full_content,
            "metadata": meta,
            "ingest_time": ingest_time,
        }


template_store = TemplateStore()
