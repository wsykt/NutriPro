# -*- coding: utf-8 -*-
"""任务检查点：阶段产物的持久化（T6 / 契约 C08）。

为什么需要
----------
`background_store.py` 只记了"任务是什么状态"。但任务失败后要能**接着跑**，
光知道"它跑到 RUNNING 了"没用 —— 得知道"它跑完了哪几步、每步产出是什么"。

否则重试只能从头来。对一次要调用十几次模型的任务，这很贵。

C08 的边界
----------
> 保存可恢复输入/证据/版本/正文/报告及成本，**最小化个人数据**

所以这里**不存**：
- 用户原始对话/提问（可能含隐私）
- 完整 prompt（体积大，且能由输入重建）

只存**结构化中间结果**：解析出的字段、检索到的证据 ID、生成的正文、报告摘要。

判断标准：如果这个数据泄露，会不会暴露用户的个人情况？
- 检索到的知识条目 ID → 不会，存
- 用户说"我最近血压高" → 会，不存

阶段
----
阶段名由调用方定义（`extract` / `retrieve` / `generate` / `validate`），
本模块不预设流程 —— 不同任务类型的阶段不一样。
"""

import json
import os
import time
from typing import Any, Dict, List, Optional

from config.settings import settings
from utils.sqlite_utils import get_conn, init_db
import logging

logger = logging.getLogger(__name__)


class CheckpointStore:
    """阶段产物存储（SQLite）。"""

    def __init__(self, db_path: Optional[str] = None):
        os.makedirs(settings.DATA_DIR, exist_ok=True)
        self.db_path = db_path or os.path.join(
            settings.DATA_DIR, "background_tasks.db")
        self.ensure_table()

    def ensure_table(self) -> None:
        init_db(
            self.db_path,
            ddl_statements=["""
                CREATE TABLE IF NOT EXISTS task_checkpoint (
                    task_id      TEXT NOT NULL,
                    stage        TEXT NOT NULL,
                    payload_json TEXT,
                    created_at   REAL,
                    PRIMARY KEY (task_id, stage)
                )
            """,
            """
                CREATE INDEX IF NOT EXISTS idx_ckpt_task
                    ON task_checkpoint (task_id)
            """],
        )

    # ---------------- 写 ----------------

    def save(self, task_id: str, stage: str, payload: Any) -> bool:
        """保存某阶段的产物。

        同一 (task_id, stage) 重复保存会覆盖 —— 阶段重跑时应该用新结果，
        而不是留下两份互相矛盾的记录。

        @return 是否成功。失败返回 False 而不抛异常：检查点写不进去
                不该让任务本身崩掉，但调用方应该知道（可能影响后续恢复）。
        """
        try:
            body = json.dumps(payload, ensure_ascii=False, default=str)
        except (TypeError, ValueError) as e:
            logger.warning(f"检查点不可序列化 task={task_id} stage={stage}: {e}")
            return False

        conn = get_conn(self.db_path)
        try:
            conn.execute("""
                INSERT INTO task_checkpoint (task_id, stage, payload_json, created_at)
                VALUES (?,?,?,?)
                ON CONFLICT(task_id, stage) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    created_at   = excluded.created_at
            """, (task_id, stage, body, time.time()))
            conn.commit()
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning(f"检查点写入失败 task={task_id} stage={stage}: {e}")
            return False
        finally:
            conn.close()

    def clear(self, task_id: str) -> None:
        """任务成功后清理检查点。

        为什么要清：产物里可能有正文、报告这类内容，任务已经完成就不该再留一份。
        """
        conn = get_conn(self.db_path)
        try:
            conn.execute("DELETE FROM task_checkpoint WHERE task_id = ?", (task_id,))
            conn.commit()
        finally:
            conn.close()

    # ---------------- 读 ----------------

    def get(self, task_id: str, stage: str) -> Optional[Any]:
        conn = get_conn(self.db_path)
        try:
            row = conn.execute(
                "SELECT payload_json FROM task_checkpoint WHERE task_id = ? AND stage = ?",
                (task_id, stage),
            ).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        try:
            return json.loads(row[0])
        except (TypeError, ValueError):
            return None

    def all_stages(self, task_id: str) -> Dict[str, Any]:
        """取该任务所有已完成阶段，按完成时间升序。

        恢复时用它判断"跑到哪了、哪些能复用"。
        """
        conn = get_conn(self.db_path)
        try:
            rows = conn.execute(
                "SELECT stage, payload_json FROM task_checkpoint "
                "WHERE task_id = ? ORDER BY created_at ASC",
                (task_id,),
            ).fetchall()
        finally:
            conn.close()

        out: Dict[str, Any] = {}
        for stage, raw in rows:
            try:
                out[stage] = json.loads(raw) if raw else None
            except (TypeError, ValueError):
                out[stage] = None
        return out

    def completed_stages(self, task_id: str) -> List[str]:
        return list(self.all_stages(task_id).keys())
