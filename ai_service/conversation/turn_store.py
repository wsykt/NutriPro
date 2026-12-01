# -*- coding: utf-8 -*-
"""对话回答存档 + 标号 + 多分支（Task #81 骨架）。

用户需求（2026-10-16）："保存住我们给用户的回答然后进行标号，
这样便于后续进行多分支对话"。

设计目标
--------
1. **标号**：每条 assistant 回答在「单次会话内」获得一个稳定、单调递增的整数
   ``seq``（如 1,2,3…），永不回收/复用——即使某分支被弃用，其编号也保留，
   保证任何历史回答都有永久句柄（``#12``）。
2. **多分支**：一次对话可在任意回答后分叉。分叉点由 ``parent_seq`` 记录
   （该轮从哪个回答派生）；同一父回答下的并行分叉用 ``branch_label``
   （``main`` / ``b1`` / ``b2`` …）区分。整条对话因此是棵**树**而非线性日志。
3. **存档**：除原文外顺带存 capability / goal / intent，便于后续按能力/目标
   召回某条回答（例如"把上次给的降糖食谱再调一下"）。

与既有代码的关系
----------------
- ``conversation/store.py`` 是**扁平消息流**（不标号、不分支），本模块在其之上
  提供「带标号的分支树」视图；两者可并行存在，本模块不改动既有表。
- 暂不接入 ``chat.py``（用户说"后续我们可能还要"）——本文件只是骨架 + 单测，
  落地接线另立任务。

数据模型（一棵以回答为节点的对话树）
------------------------------------
- 根：``parent_seq = NULL``（会话第一条 user 消息）。
- 任一后续轮：``parent_seq`` = 它跟随的那条回答的 ``seq``。
- 同一 ``parent_seq`` 下出现 ≥2 个不同 ``branch_label`` ⇒ 这里发生了分叉。
- ``main`` 是主线的固定标签；并行支线自动/手动标记为 ``b1``/``b2``…
"""
import json
import os
import sqlite3
import time
from collections import defaultdict
from typing import Any, Dict, List, Optional

from utils.sqlite_utils import get_conn, init_db
from config.settings import settings


class TurnStore:
    """带标号与分支的对话回答存档（SQLite 持久化）。"""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path or os.path.join(settings.DATA_DIR, "turns.db")
        self.ensure_table()

    def ensure_table(self) -> None:
        init_db(
            self.db_path,
            ddl_statements=["""
                CREATE TABLE IF NOT EXISTS answer_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    capability TEXT DEFAULT '',
                    goal TEXT DEFAULT '',
                    intent TEXT DEFAULT '',
                    parent_seq INTEGER,
                    branch_label TEXT DEFAULT 'main',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    execution_json TEXT,
                    outcome_json TEXT,
                    UNIQUE(conversation_id, seq)
                )
            """],
            indexes=[
                "CREATE INDEX IF NOT EXISTS idx_turns_conv ON answer_turns(conversation_id)",
                "CREATE INDEX IF NOT EXISTS idx_turns_parent ON answer_turns(conversation_id, parent_seq)",
            ],
        )

        # 老库升级：execution/outcome 是后加的（旧行为 NULL，读时映射 unknown）
        try:
            conn = get_conn(self.db_path)
            try:
                for col in ("execution_json", "outcome_json"):
                    try:
                        conn.execute(f"ALTER TABLE answer_turns ADD COLUMN {col} TEXT")
                        conn.commit()
                    except Exception:
                        pass  # 列已存在
            finally:
                conn.close()
        except Exception:
            pass

    # ---- 写入 ----------------------------------------------------------
    def append(self, conversation_id: str, role: str, content: str, *,
               capability: str = "", goal: str = "", intent: str = "",
               parent_seq: Optional[int] = None,
               branch_label: str = "main",
               execution: Optional[Dict[str, Any]] = None,
               outcome: Optional[Dict[str, Any]] = None) -> int:
        """追加一条轮次，返回本会话内稳定标号 ``seq``。

        并发安全（为什么必须包事务）：seq 分配是「先 SELECT MAX(seq) 再
        INSERT」的两步。两个连接（FastAPI 线程池 / 并行能力分发都会真的
        并发）同时读到同一个 MAX，就会都去插同一个 seq —— 第二个撞
        ``UNIQUE(conversation_id, seq)`` 抛 IntegrityError，整次存档 500。
        WAL + busy_timeout 只治「database is locked」，治不了这个逻辑竞争。
        现在写入包在 ``BEGIN IMMEDIATE`` 里：先拿写锁再读 MAX，读到的必是
        最新值；另配 IntegrityError 有限重试兜底（锁等待超时等极端情况）。
        """
        last_err: Optional[sqlite3.IntegrityError] = None
        for attempt in range(3):
            conn = get_conn(self.db_path)
            try:
                # 手动事务：python 默认 isolation_level 会隐式 BEGIN，
                # 与手写 BEGIN IMMEDIATE 撞车，故先切自动提交
                conn.isolation_level = None
                conn.execute("BEGIN IMMEDIATE")
                cur = conn.cursor()
                cur.execute(
                    "SELECT COALESCE(MAX(seq),0) FROM answer_turns WHERE conversation_id=?",
                    (conversation_id,))
                seq = cur.fetchone()[0] + 1
                cur.execute(
                    "INSERT INTO answer_turns "
                    "(conversation_id, seq, role, content, capability, goal, intent, "
                    " parent_seq, branch_label, execution_json, outcome_json) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (conversation_id, seq, role, content, capability, goal,
                     intent, parent_seq, branch_label,
                     json.dumps(execution, ensure_ascii=False) if execution else None,
                     json.dumps(outcome, ensure_ascii=False) if outcome else None))
                conn.execute("COMMIT")
                return seq
            except sqlite3.IntegrityError as e:
                # seq 撞车（竞争漏网）：回滚后重读重试
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                last_err = e
                time.sleep(0.05 * (attempt + 1))
            finally:
                conn.close()
        raise last_err  # type: ignore[misc]

    def next_branch_label(self, conversation_id: str, parent_seq: int) -> str:
        """给定父回答，返回下一个可用支线标签（main 已占则 b1/b2…）。"""
        existing = {t["branch_label"] for t in self.list_all(conversation_id)
                    if t["parent_seq"] == parent_seq}
        if "main" not in existing:
            return "main"
        i = 1
        while f"b{i}" in existing:
            i += 1
        return f"b{i}"

    # ---- 读取 ----------------------------------------------------------
    def get(self, conversation_id: str, seq: int) -> Optional[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT seq, role, content, capability, goal, intent, parent_seq, branch_label, "
                "       execution_json, outcome_json "
                "FROM answer_turns WHERE conversation_id=? AND seq=?",
                (conversation_id, seq))
            row = cur.fetchone()
        finally:
            conn.close()
        return self._row_to_dict(row) if row else None

    def list_all(self, conversation_id: str) -> List[Dict[str, Any]]:
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT seq, role, content, capability, goal, intent, parent_seq, branch_label, "
                "       execution_json, outcome_json "
                "FROM answer_turns WHERE conversation_id=? ORDER BY seq ASC",
                (conversation_id,))
            rows = cur.fetchall()
        finally:
            conn.close()
        return [self._row_to_dict(r) for r in rows]

    def list_branch(self, conversation_id: str, branch_label: str) -> List[Dict[str, Any]]:
        """取某条支线（同一 branch_label）的全部轮次，按 seq 升序。"""
        return [t for t in self.list_all(conversation_id)
                if t["branch_label"] == branch_label]

    def list_branches(self, conversation_id: str) -> Dict[int, List[str]]:
        """返回分叉点：``{parent_seq: [branch_label, ...]}``（仅含 ≥2 条支线的父）。"""
        groups: Dict[int, set] = defaultdict(set)
        for t in self.list_all(conversation_id):
            if t["parent_seq"] is not None:
                groups[t["parent_seq"]].add(t["branch_label"])
        return {p: sorted(v) for p, v in groups.items() if len(v) > 1}

    def get_path_to(self, conversation_id: str, seq: int) -> List[Dict[str, Any]]:
        """从根沿 parent_seq 回溯到 ``seq``，返回由根到该轮的完整路径。"""
        by_seq = {t["seq"]: t for t in self.list_all(conversation_id)}
        path: List[Dict[str, Any]] = []
        cur: Optional[int] = seq
        guard = 0
        while cur is not None and guard < 10000:
            t = by_seq.get(cur)
            if not t:
                break
            path.append(t)
            cur = t["parent_seq"]
            guard += 1
        path.reverse()
        return path

    # ---- 隐私 ----------------------------------------------------------
    def purge_conversation(self, conversation_id: str) -> int:
        """删除某会话全部存档（隐私删除，对应记忆系统的 delete_user 同类诉求）。"""
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute("DELETE FROM answer_turns WHERE conversation_id=?",
                        (conversation_id,))
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()

    # ---- 工具 ----------------------------------------------------------
    @staticmethod
    def label(seq: int) -> str:
        """人类可读标号。"""
        return f"#{seq}"

    @staticmethod
    def _row_to_dict(row) -> Dict[str, Any]:
        """行 → 字典。**旧行的 execution 为 NULL 时映射 unknown，不映射 normal**。

        为什么这点很重要：把"没记录"当成"正常"，等于给旧数据盖了个"已验证正常"的章。
        用户看到一条历史回答，会以为当时是模型正常生成的 —— 但它可能根本没有执行状态记录。
        """
        def _load(idx: int):
            raw = row[idx] if len(row) > idx else None
            if not raw:
                return None
            try:
                v = json.loads(raw)
                return v if isinstance(v, dict) else None
            except Exception:
                return None

        execution = _load(8)
        outcome = _load(9)
        if execution is None:
            exec_status = "unknown"
        elif execution.get("degraded"):
            exec_status = "degraded"
        else:
            exec_status = "normal"
        return {
            "seq": row[0], "role": row[1], "content": row[2],
            "capability": row[3], "goal": row[4], "intent": row[5],
            "parent_seq": row[6], "branch_label": row[7],
            "execution": execution,
            "execution_status": exec_status,
            "outcome": outcome,
        }


store = TurnStore()
