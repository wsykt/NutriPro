# -*- coding: utf-8 -*-
"""会话态任务卡存储（P3-P1 多轮任务闭环）。

为什么不能复用 routers/tasks.py / async_task_service
---------------------------------------------------
那两个是**后台长任务**：一次提交、后台线程跑完、结果落文件，
生命周期是"提交 → 运行 → 完成"，与用户后续对话无关。

本模块要的是**对话内的持续任务**：
- 随每轮对话演进（"订本周计划" → "周二换蒸鱼" → ...）；
- 每次修改版本号 +1（能回答"改过哪几版"）；
- 任务卡本身是 AI 生成物 → 变更走 P3-P0 回滚门（可召回/替换）。

两套状态机混用会把"任务进度"与"作业执行"搅在一起，所以刻意分开。

状态机：``active → completed / cancelled``（终态不可回退）。
"""

import json
import os
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from config.settings import settings
from utils.sqlite_utils import get_conn, init_db
import logging

logger = logging.getLogger(__name__)

STATUS_ACTIVE = "active"
STATUS_COMPLETED = "completed"
STATUS_CANCELLED = "cancelled"
_VALID_STATUS = {STATUS_ACTIVE, STATUS_COMPLETED, STATUS_CANCELLED}


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class TaskCardStore:
    """会话态任务卡存储（SQLite，WAL）。"""

    def __init__(self, db_path: Optional[str] = None):
        os.makedirs(settings.DATA_DIR, exist_ok=True)
        self.db_path = db_path or getattr(
            settings, "TASK_CARDS_DB_PATH",
            os.path.join(settings.DATA_DIR, "task_cards.db"))
        self.ensure_table()

    def ensure_table(self):
        init_db(
            self.db_path,
            ddl_statements=["""
                CREATE TABLE IF NOT EXISTS task_cards (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT UNIQUE NOT NULL,
                    conversation_id TEXT,
                    user_id INTEGER,
                    type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    version INTEGER NOT NULL DEFAULT 1,
                    items TEXT,
                    note TEXT,
                    generation_id TEXT,
                    created_at TIMESTAMP,
                    updated_at TIMESTAMP
                )
            """],
            indexes=[
                "CREATE INDEX IF NOT EXISTS idx_tc_conv ON task_cards(conversation_id)",
                "CREATE INDEX IF NOT EXISTS idx_tc_status ON task_cards(status)",
                "CREATE INDEX IF NOT EXISTS idx_tc_conv_status ON task_cards(conversation_id, status)",
            ],
        )

    # ------------------------------------------------------------------
    # 写
    # ------------------------------------------------------------------
    def create(self, *, conversation_id: str, user_id: Any = None,
               task_type: str, title: str,
               items: Optional[List[Dict[str, Any]]] = None,
               note: str = "") -> Dict[str, Any]:
        """建一张新任务卡（version=1, status=active）。"""
        if not (conversation_id or "").strip():
            raise ValueError("conversation_id 必填 —— 任务卡是会话态的，没有会话无法追踪")
        if not (task_type or "").strip() or not (title or "").strip():
            raise ValueError("task_type / title 必填")
        task_id = uuid.uuid4().hex
        now = _now_iso()
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                """INSERT INTO task_cards
                   (task_id, conversation_id, user_id, type, title, status,
                    version, items, note, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, 'active', 1, ?, ?, ?, ?)""",
                (task_id, conversation_id, user_id, task_type, title,
                 json.dumps(items or [], ensure_ascii=False), note,
                 now, now),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get(task_id)

    def update(self, task_id: str, *, items: Optional[List[Dict[str, Any]]] = None,
               title: Optional[str] = None, note: Optional[str] = None,
               status: Optional[str] = None) -> Dict[str, Any]:
        """更新任务卡：version +1。只对 active 卡生效（终态不可回退）。"""
        rec = self.get(task_id)
        if rec is None:
            raise KeyError(f"task_id 不存在: {task_id}")
        if rec["status"] != STATUS_ACTIVE:
            raise ValueError(f"任务卡已处于终态（{rec['status']}），不可修改")
        if status is not None and status not in _VALID_STATUS:
            raise ValueError(f"status 必须为 {_VALID_STATUS} 之一")

        fields = ["version = version + 1", "updated_at = ?"]
        params: List[Any] = [_now_iso()]
        if items is not None:
            fields.append("items = ?")
            params.append(json.dumps(items, ensure_ascii=False))
        if title is not None:
            fields.append("title = ?")
            params.append(title)
        if note is not None:
            fields.append("note = ?")
            params.append(note)
        if status is not None:
            fields.append("status = ?")
            params.append(status)
        params.append(task_id)

        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(f"UPDATE task_cards SET {', '.join(fields)} WHERE task_id = ?",
                        params)
            conn.commit()
        finally:
            conn.close()
        return self.get(task_id)

    def cancel(self, task_id: str, note: str = "") -> Dict[str, Any]:
        """取消任务卡（终态）。"""
        rec = self.get(task_id)
        if rec is None:
            raise KeyError(f"task_id 不存在: {task_id}")
        if rec["status"] != STATUS_ACTIVE:
            return rec  # 幂等：已是终态直接返回
        merged_note = f"{rec.get('note') or ''}｜{note}".strip("｜") if note else rec.get("note")
        return self.update(task_id, status=STATUS_CANCELLED, note=merged_note)

    def set_generation_id(self, task_id: str, generation_id: str) -> Dict[str, Any]:
        """记录任务卡当前版本对应的生成物 ID（回滚门关联），不计版本号。"""
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                "UPDATE task_cards SET generation_id = ? WHERE task_id = ?",
                (generation_id, task_id),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get(task_id)

    # ------------------------------------------------------------------
    # 读
    # ------------------------------------------------------------------
    def get(self, task_id: str) -> Optional[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute("SELECT * FROM task_cards WHERE task_id = ?", (task_id,))
            row = cur.fetchone()
        finally:
            conn.close()
        return self._row_to_dict(row) if row else None

    def active_for_conversation(self, conversation_id: str) -> Optional[Dict[str, Any]]:
        """取该会话当前活跃任务卡（同一会话同时只允许一张活跃卡）。

        多张 active 的取舍：取最新一张 —— "最新意图优先"比"报错"更符合对话直觉。
        """
        cards = self.list_for_conversation(conversation_id, status=STATUS_ACTIVE, limit=1)
        return cards[0] if cards else None

    def list_for_conversation(self, conversation_id: str,
                              status: Optional[str] = None,
                              limit: int = 20) -> List[Dict[str, Any]]:
        clauses = ["conversation_id = ?"]
        params: List[Any] = [conversation_id]
        if status:
            clauses.append("status = ?")
            params.append(status)
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                f"SELECT * FROM task_cards WHERE {' AND '.join(clauses)} "
                f"ORDER BY updated_at DESC, id DESC LIMIT ?",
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
        cols = ["id", "task_id", "conversation_id", "user_id", "type", "title",
                "status", "version", "items", "note", "generation_id",
                "created_at", "updated_at"]
        d = dict(zip(cols, row))
        if d.get("items"):
            try:
                d["items"] = json.loads(d["items"])
            except Exception:
                logger.debug("任务卡 items JSON 损坏，按空处理")
                d["items"] = []
        else:
            d["items"] = []
        return d


# 单例（与 conversation.store / generations.store 同构）
task_card_store = TaskCardStore()
