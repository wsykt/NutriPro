# -*- coding: utf-8 -*-
"""AI 生成物版本化 + 召回/替换存储（回滚门的数据层）。

为什么需要生成物回滚门
----------------------
P3 的主动式(E)/agentic(C) 让系统**主动**往外推内容（提醒、任务卡）。
一旦推错（误触达、给错建议），必须有**用户/运营可一键撤回**的能力，
否则"AI 主动发东西"本身就是合规与体验风险。本存储就是那道门：

- 每一条对外生成物都落一条记录（id / user_id / type / version /
  prompt_version / content / status）；
- 出错时 recall（撤回）或 replace（发更正版并链接旧版）；
- 下游展示前用 ``is_active`` 判断"这条还能不能显示"。

与 prompts/registry.py 的分工：
- registry 管**模板**（prompt 文本）的灰度与回滚（改文件/reload 即生效）；
- 本存储管**已产出的内容**（具体某条提醒/任务卡）的撤回与更正。
两层互补：模板回滚防"以后还错"，内容召回治"已经错的"。
"""

import json
import os
import sqlite3
from typing import Any, Dict, List, Optional

from config.settings import settings
from prompts.registry import content_version as _content_version
from utils.sqlite_utils import get_conn, init_db
import logging

logger = logging.getLogger(__name__)

# 生成物状态机
STATUS_ACTIVE = "active"
STATUS_RECALLED = "recalled"
STATUS_REPLACED = "replaced"
_VALID_STATUS = {STATUS_ACTIVE, STATUS_RECALLED, STATUS_REPLACED}

# 生成物类型（仅作约定与可读，不强制白名单——未来可扩展）
TYPE_CHAT = "chat"
TYPE_TASK_CARD = "task_card"
TYPE_PROACTIVE = "proactive_notification"
TYPE_ARTICLE = "article"


def _now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


class GenerationStore:
    """生成物版本化存储（SQLite，WAL）。"""

    def __init__(self, db_path: Optional[str] = None):
        os.makedirs(settings.DATA_DIR, exist_ok=True)
        self.db_path = db_path or getattr(
            settings, "GENERATIONS_DB_PATH",
            os.path.join(settings.DATA_DIR, "generations.db"))
        self.ensure_table()

    def ensure_table(self):
        init_db(
            self.db_path,
            ddl_statements=["""
                CREATE TABLE IF NOT EXISTS generations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    generation_id TEXT UNIQUE NOT NULL,
                    user_id INTEGER,
                    type TEXT NOT NULL,
                    version TEXT NOT NULL,
                    prompt_version TEXT,
                    content TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    replaced_by TEXT,
                    meta TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP,
                    recalled_at TIMESTAMP,
                    recall_reason TEXT
                )
            """],
            indexes=[
                "CREATE INDEX IF NOT EXISTS idx_gen_user_id ON generations(user_id)",
                "CREATE INDEX IF NOT EXISTS idx_gen_status ON generations(status)",
                "CREATE INDEX IF NOT EXISTS idx_gen_type ON generations(type)",
                "CREATE INDEX IF NOT EXISTS idx_gen_user_status ON generations(user_id, status)",
            ],
        )

    # ------------------------------------------------------------------
    # 写
    # ------------------------------------------------------------------
    def record(self, gen_type: str, content: str, user_id: Any = None,
               version: Optional[str] = None,
               prompt_version: Optional[str] = None,
               meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """落一条新的生成物记录（默认 active）。

        ``version`` 缺省由内容哈希派生（与 prompt 版本同源思路：
        相同内容 = 相同版本，跨环境可比对）。
        """
        if not gen_type or not isinstance(gen_type, str):
            raise ValueError("gen_type 必填且为字符串")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("content 必填且为字符串")
        import uuid

        generation_id = uuid.uuid4().hex
        content_version_ = version or _content_version(content)
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                """INSERT INTO generations
                   (generation_id, user_id, type, version, prompt_version,
                    content, status, meta, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)""",
                (generation_id, user_id, gen_type, content_version_,
                 prompt_version, content,
                 json.dumps(meta or {}, ensure_ascii=False),
                 _now_iso(), _now_iso()),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get(generation_id)

    def recall(self, generation_id: str, user_id: Any = None,
               reason: Optional[str] = None) -> Dict[str, Any]:
        """撤回一条生成物：status -> recalled，下游 is_active 返回 False。

        不可撤回已撤回/已替换的记录（幂等保护，避免覆盖 replaced_by 链接）。
        """
        rec = self.get(generation_id)
        if rec is None:
            raise KeyError(f"generation_id 不存在: {generation_id}")
        if (user_id is not None and rec.get("user_id") is not None
                and str(rec.get("user_id")) != str(user_id)):
            raise PermissionError("user_id 与记录所属用户不一致")
        if rec["status"] != STATUS_ACTIVE:
            # 已撤回/已替换：直接返回当前态，不报错（幂等）
            return rec
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                """UPDATE generations
                   SET status='recalled', recalled_at=?, recall_reason=?,
                       updated_at=?
                   WHERE generation_id=?""",
                (_now_iso(), reason, _now_iso(), generation_id),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get(generation_id)

    def replace(self, generation_id: str, new_content: str,
                user_id: Any = None, version: Optional[str] = None,
                prompt_version: Optional[str] = None,
                meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """发出更正版：旧记录 status -> replaced（并记 replaced_by），
        新记录 active，返回**新**记录。

        典型场景：主动提醒发错了一句话，运营/系统用 replace 推一条更正，
        旧提醒从前端消失、更正版出现，且两者都保留以便审计"改了什么"。
        """
        if not isinstance(new_content, str) or not new_content.strip():
            raise ValueError("new_content 必填且为字符串")
        rec = self.get(generation_id)
        if rec is None:
            raise KeyError(f"generation_id 不存在: {generation_id}")
        if (user_id is not None and rec.get("user_id") is not None
                and str(rec.get("user_id")) != str(user_id)):
            raise PermissionError("user_id 与记录所属用户不一致")
        if rec["status"] != STATUS_ACTIVE:
            raise ValueError("只能替换仍 active 的生成物")

        import uuid

        new_id = uuid.uuid4().hex
        new_version = version or _content_version(new_content)
        now = _now_iso()
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            # 旧记录：标 replaced + 指向新记录
            cur.execute(
                """UPDATE generations SET status='replaced', replaced_by=?,
                       updated_at=? WHERE generation_id=?""",
                (new_id, now, generation_id),
            )
            # 新记录：active，meta 里记 parent（被替换的旧 id）
            new_meta = dict(meta or {})
            new_meta["replaces"] = generation_id
            cur.execute(
                """INSERT INTO generations
                   (generation_id, user_id, type, version, prompt_version,
                    content, status, replaced_by, meta, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'active', NULL, ?, ?, ?)""",
                (new_id, rec.get("user_id"), rec["type"], new_version,
                 prompt_version, new_content,
                 json.dumps(new_meta, ensure_ascii=False), now, now),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get(new_id)

    # ------------------------------------------------------------------
    # 读
    # ------------------------------------------------------------------
    def get(self, generation_id: str) -> Optional[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT * FROM generations WHERE generation_id=?",
                (generation_id,))
            row = cur.fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return self._row_to_dict(row)

    def is_active(self, generation_id: str) -> bool:
        """下游展示前调用：这条生成物还能不能显示。"""
        rec = self.get(generation_id)
        return bool(rec) and rec["status"] == STATUS_ACTIVE

    def list_for_user(self, user_id: Any = None, status: Optional[str] = None,
                      gen_type: Optional[str] = None,
                      limit: int = 200) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if user_id is not None:
            clauses.append("user_id=?")
            params.append(user_id)
        if status:
            clauses.append("status=?")
            params.append(status)
        if gen_type:
            clauses.append("type=?")
            params.append(gen_type)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                f"SELECT * FROM generations {where} "
                f"ORDER BY created_at DESC LIMIT ?",
                params + [limit])
            rows = cur.fetchall()
        finally:
            conn.close()
        return [self._row_to_dict(r) for r in rows]

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_dict(row) -> Dict[str, Any]:
        cols = [
            "id", "generation_id", "user_id", "type", "version",
            "prompt_version", "content", "status", "replaced_by", "meta",
            "created_at", "updated_at", "recalled_at", "recall_reason",
        ]
        d = dict(zip(cols, row))
        if d.get("meta"):
            try:
                d["meta"] = json.loads(d["meta"])
            except Exception:
                logger.debug("generation meta JSON 损坏，原样保留字符串")
                pass  # 损坏的 meta 不致命，原样保留字符串
        return d


# 单例（与 conversation.store / feedback.store 同构）
generation_store = GenerationStore()


def record_generation(gen_type: str, content: str, **kwargs) -> Dict[str, Any]:
    """模块级便捷入口：记录一条生成物（供 chat / 任务卡 / 主动式调用）。

    调用方只需 ``record_generation("proactive_notification", text,
    user_id=u, prompt_version=v, meta={...})`` 即可拿到 generation_id，
    之后用 ``generation_store.recall/get/is_active`` 管理撤回与展示判断。
    """
    return generation_store.record(gen_type, content, **kwargs)
