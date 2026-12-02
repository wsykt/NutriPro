# -*- coding: utf-8 -*-
"""长期记忆存储（P2：跨会话沉淀"用户是谁"）。

定位（与相邻两套机制的分工，必须分清）
--------------------------------------
- **档案 profile**：用户显式填写的结构化字段（身高/体重/慢病…），体检式；
- **长期记忆（本模块）**：对话中自然沉淀的碎片——禁忌（不吃/过敏）、
  偏好（爱吃什么）、习惯（作息/运动）、目标（减脂/控糖）。
- **飞轮 flywheel**：评审沉淀的优质回答样本，服务生成质量。
一句话：飞轮记"答案好不好"，记忆记"用户是谁"。

设计原则
--------
1. **宁缺毋滥**：错误记忆会污染之后所有回答，所以写入只走
   高置信规则抽取（见 extractor.py），模型辅助抽取留待记忆评测集建立后。
2. **去重**：同用户 + 同类型 + 同内容唯一（UNIQUE 约束兜底），
   重复写入幂等返回 None（调用方据此判断"是否新增"）。
3. **可退休**：用户说"我现在吃香菜了" → retire，旧记忆不再注入。
4. **有界注入**：单次最多注入 MEMORY_MAX_INJECT 条，防 prompt 膨胀。
"""

import logging
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, List, Optional

from config.settings import settings

logger = logging.getLogger(__name__)

KIND_CONSTRAINT = "constraint"   # 禁忌：不吃香菜 / 对花生过敏 / 素食者
KIND_PREFERENCE = "preference"   # 偏好：爱吃辣 / 喜欢清淡
KIND_HABIT = "habit"             # 习惯：习惯早上运动 / 一般晚上吃得少
KIND_GOAL = "goal"               # 目标：正在减脂 / 控糖
KIND_HEALTH = "health"           # 健康声明：患有糖尿病（第一人称，折叠自 v1.0 旧系统）
KINDS = (KIND_CONSTRAINT, KIND_PREFERENCE, KIND_HABIT, KIND_GOAL, KIND_HEALTH)

STATUS_ACTIVE = "active"
STATUS_RETIRED = "retired"
STATUS_EXPIRED = "expired"      # 失效：时间到期或用户主动标记不再适用
STATUS_SUPERSEDED = "superseded"  # 被新事实取代：保留历史，标记当前有效值
STATUS_DELETED = "deleted"        # 已遗忘：立即不可检索，审计行保留

# 耐久度三分类：只有 stable / phase 进入长期记忆，transient 不固化。
DURABILITY_STABLE = "stable"      # 稳定事实：长期过敏、慢病、忌口
DURABILITY_PHASE = "phase"        # 阶段状态：正在减重、孕产期
DURABILITY_TRANSIENT = "transient"  # 一次性偏好：今天不想吃辣（不入库）
DURABILITIES = (DURABILITY_STABLE, DURABILITY_PHASE, DURABILITY_TRANSIENT)

# 用户是否确认过：未确认推断只标 pending，不作为事实注入/参与硬约束。
CONFIRM_CONFIRMED = "confirmed"
CONFIRM_PENDING = "pending"
CONFIRMATIONS = (CONFIRM_CONFIRMED, CONFIRM_PENDING)

# P1 候选态（独立于 memories：候选不存在于记忆表，注入/硬约束天然看不到）。
CANDIDATE_PENDING = "pending"
CANDIDATE_CONFIRMED = "confirmed"
CANDIDATE_REJECTED = "rejected"
CANDIDATE_STATUSES = (CANDIDATE_PENDING, CANDIDATE_CONFIRMED, CANDIDATE_REJECTED)
# 来源字段（回答"这条记忆来自哪次对话/哪一轮/哪次任务"）
ORIGIN_FIELDS = ("origin_conversation_id", "origin_turn_seq",
                 "origin_run_id", "origin_trace_id", "origin_actor_id")

_DEFAULT_DURABILITY = {
    KIND_CONSTRAINT: DURABILITY_STABLE,
    KIND_HEALTH: DURABILITY_STABLE,
    KIND_HABIT: DURABILITY_STABLE,
    KIND_PREFERENCE: DURABILITY_STABLE,
    KIND_GOAL: DURABILITY_PHASE,
}

_UNSET = object()


class CandidateResolveError(Exception):
    """候选确认/拒绝失败（带稳定机器码与 HTTP 状态码）。

    事务内抛出的失败会随连接关闭整笔回滚：候选状态、记忆事实、审计
    三者要么全部生效，要么都不生效。
    """

    def __init__(self, code: str, status_code: int = 409):
        self.code = code
        self.status_code = status_code
        super().__init__(code)

# 注入块里使用的短标签（记忆块可读性）
KIND_LABELS = {
    KIND_CONSTRAINT: "禁忌",
    KIND_PREFERENCE: "偏好",
    KIND_HABIT: "习惯",
    KIND_GOAL: "目标",
    KIND_HEALTH: "健康",
}

# 注入优先级：安全相关先行（禁忌/健康 > 目标 > 偏好 > 习惯）。
# 全量注入时有上限，绝不让一条新习惯把老过敏挤出去。
_KIND_PRIORITY = {
    KIND_CONSTRAINT: 0,
    KIND_HEALTH: 1,
    KIND_GOAL: 2,
    KIND_PREFERENCE: 3,
    KIND_HABIT: 4,
}


def _now_iso() -> str:
    # 微秒级：V2.1 热层按 created_at 排序取"最近说的"，秒级时间戳会让
    # 同一秒内写入的多条记忆顺序不确定（热层随机漏掉刚说的那条）。
    # 老数据（秒级）与新数据比较仍然正确：前缀相同、更长的更大。
    return datetime.now().isoformat(timespec="microseconds")


def _actor_label(origin_actor_id: Any, subject_id: str) -> str:
    """审计里的操作人标签：本人写记为 user，代管写记为 guardian:<id>。"""
    try:
        actor = int(origin_actor_id)
    except (TypeError, ValueError):
        return "user"
    return "user" if str(actor) == str(subject_id) else f"guardian:{actor}"


class MemoryStore:
    """长期记忆存储（SQLite）。

    每次操作短连接（无长驻句柄），连接上下文负责提交与关闭。
    与 generations / tasks / proactive 各库平级、互不依赖。
    """

    def __init__(self, db_path: Optional[str] = None):
        os.makedirs(settings.DATA_DIR, exist_ok=True)
        # 键名必须是 LONG_TERM_MEMORY_DB_PATH：MEMORY_DB_PATH 属于 v1.0 旧记忆
        # 模块（conversation/memory_extract.py → ./data/user_memory.db），
        # 同名会互相覆盖（2026-10-15 踩过，见 settings.py 该处注释）。
        self.db_path = db_path or getattr(
            settings, "LONG_TERM_MEMORY_DB_PATH",
            os.path.join(settings.DATA_DIR, "memories.db"))
        self._ensure_table()

    # ------------------------------------------------------------
    # 连接
    # ------------------------------------------------------------

    @contextmanager
    def _cursor(self, immediate: bool = False):
        # 统一走 get_conn（WAL + busy_timeout）：此前裸 sqlite3.connect 拿不到
        # WAL 与锁等待，并发下更易 database is locked（与其它 store 行为不一致）。
        from utils.sqlite_utils import get_conn
        conn = get_conn(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            if immediate:
                # 需要「读-判断-写」一致的事务（候选确认/拒绝）必须一开始就拿
                # 写锁：否则两个连接可能读到同一个 pending 快照，各自写成功。
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        finally:
            # 未 commit 就退出（含异常）时 close 触发回滚，整笔事务不生效。
            conn.close()

    def _ensure_table(self) -> None:
        with self._cursor() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS memories (
                    id           TEXT PRIMARY KEY,
                    user_id      TEXT NOT NULL,
                    kind         TEXT NOT NULL,
                    content      TEXT NOT NULL,
                    source       TEXT DEFAULT 'chat',
                    status       TEXT DEFAULT 'active',
                    confidence   REAL DEFAULT 0.8,
                    created_at   TEXT,
                    last_hit_at  TEXT,
                    hit_count    INTEGER DEFAULT 0,
                    UNIQUE(user_id, kind, content)
                );
                CREATE INDEX IF NOT EXISTS idx_memories_user_status
                    ON memories(user_id, status);

                -- V2.1 划块：把同主题的若干条原子记忆归到一个块，
                -- 冷层按"块"检索（一次召回一整块相关记忆），而不是逐条比对。
                CREATE TABLE IF NOT EXISTS memory_blocks (
                    id          TEXT PRIMARY KEY,
                    user_id     TEXT NOT NULL,
                    topic       TEXT NOT NULL,
                    summary     TEXT DEFAULT '',
                    memory_ids  TEXT DEFAULT '',
                    status      TEXT DEFAULT 'active',
                    hit_count   INTEGER DEFAULT 0,
                    created_at  TEXT,
                    updated_at  TEXT,
                    last_hit_at TEXT,
                    UNIQUE(user_id, topic)
                );
                CREATE INDEX IF NOT EXISTS idx_blocks_user_status
                    ON memory_blocks(user_id, status);
            """)
            # 生命周期字段（docs/216）：老库原地迁移，不重建表、不丢数据。
            # - updated_at：最近一次更正时间
            # - expires_at：到期时间（ISO）；到期后即使 status 仍为 active 也不再参与推理
            # - invalidated_reason：失效/删除原因（审计）
            # - source_text：写入依据（用户原话片段或"手动添加"），只留短句
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(memories)")}
            for name, ddl in (
                ("updated_at", "TEXT"),
                ("expires_at", "TEXT"),
                ("invalidated_reason", "TEXT"),
                ("source_text", "TEXT"),
                # 治理字段（长期记忆）：老库原地迁移，历史行按"用户已确认"回填。
                ("durability", "TEXT"),
                ("confirmation", "TEXT"),
                ("confirmed_at", "TEXT"),
                ("asserted_at", "TEXT"),
                ("actor", "TEXT"),
                ("superseded_by", "TEXT"),
                ("deleted_at", "TEXT"),
                ("deleted_reason", "TEXT"),
                # P1 来源字段：一条记忆来自哪次对话/哪一轮/哪次运行/trace。
                # P3 补 origin_actor_id：代管场景下 actor 与 subject 是两个主体，
                # 只记 subject（user_id）无法回答"谁替谁写下了这条记忆"。
                ("origin_conversation_id", "TEXT"),
                ("origin_turn_seq", "INTEGER"),
                ("origin_run_id", "TEXT"),
                ("origin_trace_id", "TEXT"),
                ("origin_actor_id", "INTEGER"),
            ):
                if name not in cols:
                    conn.execute(f"ALTER TABLE memories ADD COLUMN {name} {ddl}")
            # 历史行回填：老数据均来自用户陈述/手动添加，按已确认处理；
            # goal 属阶段状态，其余为稳定事实。只填空值，不改已有值。
            conn.execute(
                "UPDATE memories SET confirmation=? WHERE confirmation IS NULL "
                "OR confirmation=''", (CONFIRM_CONFIRMED,))
            conn.execute(
                "UPDATE memories SET actor='user' WHERE actor IS NULL OR actor=''")
            for kind, durability in _DEFAULT_DURABILITY.items():
                conn.execute(
                    "UPDATE memories SET durability=? WHERE (durability IS NULL "
                    "OR durability='') AND kind=?", (durability, kind))
            conn.execute(
                "UPDATE memories SET durability=? WHERE durability IS NULL "
                "OR durability=''", (DURABILITY_STABLE,))
            # 审计表：更正/撤销/遗忘都留 before/after 快照；
            # 删除只改状态，审计行与记忆行都保留，但不再参与生成。
            conn.execute("""
                CREATE TABLE IF NOT EXISTS memory_audit (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    memory_id     TEXT NOT NULL,
                    user_id       TEXT NOT NULL,
                    action        TEXT NOT NULL,
                    actor         TEXT DEFAULT 'user',
                    reason        TEXT DEFAULT '',
                    before_content TEXT DEFAULT '',
                    after_content  TEXT DEFAULT '',
                    created_at    TEXT
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_memory_audit_user "
                "ON memory_audit(user_id, memory_id)")
            audit_cols = {r["name"] for r in conn.execute(
                "PRAGMA table_info(memory_audit)")}
            for name, ddl in (
                ("origin_conversation_id", "TEXT"),
                ("origin_turn_seq", "INTEGER"),
                ("origin_run_id", "TEXT"),
                ("origin_trace_id", "TEXT"),
                ("origin_actor_id", "INTEGER"),
            ):
                if name not in audit_cols:
                    conn.execute(
                        f"ALTER TABLE memory_audit ADD COLUMN {name} {ddl}")

            # P1 候选表：抽取结果先落这里（pending），确认后才走 memories.add。
            # 独立成表而不是塞进 memories（confirmation=pending）的理由：
            # 候选与"记忆事实"生命周期不同 —— 拒绝后要保留审计但绝不能被任何
            # 读路径看到；放进 memories 还要靠每个查询记得过滤，漏一处即泄漏。
            conn.execute("""
                CREATE TABLE IF NOT EXISTS memory_candidates (
                    id                    TEXT PRIMARY KEY,
                    user_id               TEXT NOT NULL,
                    kind                  TEXT NOT NULL,
                    content               TEXT NOT NULL,
                    confidence            REAL DEFAULT 0.8,
                    source                TEXT DEFAULT 'chat_statement',
                    source_text           TEXT DEFAULT '',
                    status                TEXT DEFAULT 'pending',
                    origin_conversation_id TEXT,
                    origin_turn_seq       INTEGER,
                    origin_run_id         TEXT,
                    origin_trace_id       TEXT,
                    origin_actor_id       INTEGER,
                    created_at            TEXT,
                    resolved_at           TEXT,
                    resolved_memory_id    TEXT DEFAULT '',
                    rejected_reason       TEXT DEFAULT '',
                    UNIQUE(user_id, kind, content)
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_candidates_user_status "
                "ON memory_candidates(user_id, status)")

    # ------------------------------------------------------------
    # 写
    # ------------------------------------------------------------

    def _audit(self, conn, *, memory_id: str, user_id: str, action: str,
               actor: str = "user", reason: str = "",
               before_content: str = "", after_content: str = "",
               origin_conversation_id: str = "",
               origin_turn_seq: Any = None,
               origin_run_id: str = "",
               origin_trace_id: str = "",
               origin_actor_id: Any = None,
               strict: bool = False) -> None:
        """写一条审计行。

        默认失败不阻断主操作（审计是旁路）；``strict=True`` 时向上抛出，
        供"记忆事实 + 候选状态 + 审计"同事务的原子路径使用 —— 审计写不进去
        就整笔回滚，避免出现"记忆生效了但没留痕"。

        P3：审计行也带 ``origin_*`` —— 回答"哪次任务/哪一轮改了什么记忆"。
        """
        try:
            conn.execute(
                "INSERT INTO memory_audit (memory_id, user_id, action, actor, "
                "reason, before_content, after_content, created_at, "
                "origin_conversation_id, origin_turn_seq, origin_run_id, "
                "origin_trace_id, origin_actor_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (memory_id, user_id, action, actor or "user",
                 (reason or "")[:200], (before_content or "")[:500],
                 (after_content or "")[:500], _now_iso(),
                 origin_conversation_id or None, origin_turn_seq,
                 origin_run_id or None, origin_trace_id or None,
                 origin_actor_id))
        except sqlite3.Error as e:
            if strict:
                raise
            logger.debug("记忆审计写入失败：%s", e)

    # 冲突判定：同一 kind 下、同一对象、极性相反才算矛盾。
    # 例："不吃香菜"(负) vs "可以吃香菜"(正)；"对花生过敏"与"不吃花生"
    # kind 不同，不互相取代（过敏是医学事实，不会因口味陈述被覆盖）。
    _SUBJECT_NEG = (
        re.compile(r"^(?:不|别)(?:喜欢)?(?:吃|喝|碰)?(.+)$"),
        re.compile(r"^(?:忌口|戒|讨厌|受不了)(?:吃|喝)?(.+)$"),
    )
    _SUBJECT_POS = (
        re.compile(r"^(?:现在)?(?:可以|能)(?:吃|喝)(.+)$"),
        re.compile(r"^(?:喜欢|爱吃|爱喝|吃|喝)(.+)$"),
    )

    @classmethod
    def _subject_polarity(cls, content: str, kind: str) -> tuple:
        """返回 (对象, 极性)；判不出返回 ('', 0)。

        只用于**同 kind 矛盾**判断，不追求语义完备：宁可漏判（两条并存），
        不误判（把互补的偏好互相取代）。
        """
        text = str(content or "").strip()
        if not text:
            return "", 0
        if kind == KIND_HEALTH and text.startswith("患有"):
            return text[2:], 1
        if "过敏" in text and kind == KIND_CONSTRAINT:
            obj = text.replace("对", "", 1).replace("过敏", "", 1).strip()
            return obj, 1
        for pat in cls._SUBJECT_NEG:
            m = pat.match(text)
            if m and m.group(1).strip():
                return m.group(1).strip(), -1
        for pat in cls._SUBJECT_POS:
            m = pat.match(text)
            if m and m.group(1).strip():
                return m.group(1).strip(), 1
        return "", 0

    def _supersede_conflicts(self, conn, *, uid: str, kind: str, content: str,
                             new_id: str, actor: str,
                             origin: Optional[Dict[str, Any]] = None,
                             strict_audit: bool = False) -> List[str]:
        """把与新记忆矛盾的活动记录标为 superseded（保留行与审计）。"""
        subject, polarity = self._subject_polarity(content, kind)
        if not subject or polarity == 0:
            return []
        rows = conn.execute(
            "SELECT id, content FROM memories WHERE user_id=? AND kind=? "
            "AND status=? AND confirmation=?",
            (uid, kind, STATUS_ACTIVE, CONFIRM_CONFIRMED)).fetchall()
        replaced: List[str] = []
        for row in rows:
            old_subject, old_polarity = self._subject_polarity(
                row["content"], kind)
            if (old_subject and old_subject == subject
                    and old_polarity == -polarity):
                conn.execute(
                    "UPDATE memories SET status=?, superseded_by=?, "
                    "updated_at=?, invalidated_reason=? WHERE id=?",
                    (STATUS_SUPERSEDED, new_id, _now_iso(),
                     "被新陈述取代", row["id"]))
                self._audit(conn, memory_id=row["id"], user_id=uid,
                            action="supersede", actor=actor,
                            reason=f"由 {new_id} 取代",
                            before_content=row["content"],
                            after_content=content, strict=strict_audit,
                            **(origin or {}))
                replaced.append(row["id"])
        return replaced

    def _insert_memory(self, conn, *, user_id: Any, content: str, kind: str,
                       source: str = "chat", confidence: float = 0.8,
                       source_text: str = "", expires_at: str = "",
                       durability: Optional[str] = None,
                       confirmation: str = CONFIRM_CONFIRMED,
                       actor: str = "user", asserted_at: str = "",
                       supersede_conflicts: bool = True,
                       origin_conversation_id: str = "",
                       origin_turn_seq: Any = None,
                       origin_run_id: str = "",
                       origin_trace_id: str = "",
                       origin_actor_id: Any = None,
                       strict_audit: bool = False) -> Optional[dict]:
        """在**调用方给定的连接/事务**里插入记忆行（去重 + 审计 + 冲突取代）。

        与 ``add`` 的唯一区别：不动事务边界。候选确认需要把这一步与候选
        状态更新放进同一个事务，事务提交/回滚由调用方决定。
        """
        content = (content or "").strip()
        uid = str(user_id).strip() if user_id is not None else ""
        if not uid or uid == "0" or not content or kind not in KINDS:
            return None
        durability = durability or _DEFAULT_DURABILITY.get(kind, DURABILITY_STABLE)
        if durability not in DURABILITIES or durability == DURABILITY_TRANSIENT:
            return None
        if confirmation not in CONFIRMATIONS:
            return None
        mid = uuid.uuid4().hex[:12]
        now = _now_iso()
        confirmed_at = now if confirmation == CONFIRM_CONFIRMED else None
        cur = conn.execute(
            "INSERT OR IGNORE INTO memories "
            "(id, user_id, kind, content, source, status, confidence, "
            "created_at, updated_at, source_text, expires_at, "
            "durability, confirmation, confirmed_at, asserted_at, actor, "
            "origin_conversation_id, origin_turn_seq, origin_run_id, "
            "origin_trace_id, origin_actor_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
            "?, ?, ?, ?, ?)",
            (mid, uid, kind, content, source, STATUS_ACTIVE,
             float(confidence), now, now,
             (source_text or "")[:120], expires_at or None,
             durability, confirmation, confirmed_at,
             (asserted_at or now), actor or "user",
             origin_conversation_id or None, origin_turn_seq,
             origin_run_id or None, origin_trace_id or None,
             origin_actor_id))
        if cur.rowcount == 0:
            return None
        origin = {
            "origin_conversation_id": origin_conversation_id,
            "origin_turn_seq": origin_turn_seq,
            "origin_run_id": origin_run_id,
            "origin_trace_id": origin_trace_id,
            "origin_actor_id": origin_actor_id,
        }
        self._audit(conn, memory_id=mid, user_id=uid, action="add",
                    actor=actor, reason=f"{durability}/{confirmation}",
                    after_content=content, strict=strict_audit, **origin)
        if supersede_conflicts and confirmation == CONFIRM_CONFIRMED:
            self._supersede_conflicts(
                conn, uid=uid, kind=kind, content=content,
                new_id=mid, actor=actor, origin=origin,
                strict_audit=strict_audit)
        row = conn.execute("SELECT * FROM memories WHERE id=?",
                           (mid,)).fetchone()
        return dict(row) if row else None

    def add(self, user_id: Any, content: str, kind: str,
            source: str = "chat", confidence: float = 0.8,
            source_text: str = "", expires_at: str = "",
            durability: Optional[str] = None,
            confirmation: str = CONFIRM_CONFIRMED,
            actor: str = "user", asserted_at: str = "",
            supersede_conflicts: bool = True,
            origin_conversation_id: str = "",
            origin_turn_seq: Any = None,
            origin_run_id: str = "",
            origin_trace_id: str = "",
            origin_actor_id: Any = None) -> Optional[dict]:
        """写入一条记忆。重复（同用户同类型同内容）或非法输入返回 None。

        依据留痕（docs/216）：``source`` 区分 ``chat_statement``（用户明确陈述）/
        ``manual``（用户手动确认添加）/ ``import`` 等；``source_text`` 截取用户
        原话片段作为证据，不存整段对话。

        治理（长期记忆）：
        - ``durability``：stable/phase 入库；transient（一次性偏好）返回 None；
        - ``confirmation``：pending 的推断**照存但不参与生成**（可被用户确认）；
        - ``supersede_conflicts``：新信息与旧记录矛盾时，旧行标 superseded
          并保留审计，不静默覆盖。
        """
        try:
            with self._cursor() as conn:
                return self._insert_memory(
                    conn, user_id=user_id, content=content, kind=kind,
                    source=source, confidence=confidence,
                    source_text=source_text, expires_at=expires_at,
                    durability=durability, confirmation=confirmation,
                    actor=actor, asserted_at=asserted_at,
                    supersede_conflicts=supersede_conflicts,
                    origin_conversation_id=origin_conversation_id,
                    origin_turn_seq=origin_turn_seq,
                    origin_run_id=origin_run_id,
                    origin_trace_id=origin_trace_id,
                    origin_actor_id=origin_actor_id)
        except sqlite3.Error as e:
            logger.warning("记忆写入失败：%s", e)
            return None

    # ------------------------------------------------------------
    # P1 候选：抽取 → pending → 用户确认/拒绝
    # ------------------------------------------------------------

    def find(self, user_id: Any, kind: str, content: str) -> Optional[dict]:
        """按（用户+类型+内容）找记忆行（含 pending/retired），用于确认去重。"""
        uid = str(user_id).strip() if user_id is not None else ""
        text = (content or "").strip()
        if not uid or not text:
            return None
        try:
            with self._cursor() as conn:
                return self._find_row_in_conn(conn, uid, kind, text)
        except sqlite3.Error:
            return None

    @staticmethod
    def _find_row_in_conn(conn, uid: str, kind: str,
                          text: str) -> Optional[dict]:
        row = conn.execute(
            "SELECT * FROM memories WHERE user_id=? AND kind=? "
            "AND content=? LIMIT 1", (uid, kind, text)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _memory_row_in_conn(conn, memory_id: str) -> Optional[dict]:
        row = conn.execute("SELECT * FROM memories WHERE id=?",
                           (memory_id,)).fetchone()
        return dict(row) if row else None

    def add_candidate(self, user_id: Any, content: str, kind: str, *,
                      confidence: float = 0.8, source: str = "chat_statement",
                      source_text: str = "",
                      origin_conversation_id: str = "",
                      origin_turn_seq: Any = None,
                      origin_run_id: str = "",
                      origin_trace_id: str = "",
                      origin_actor_id: Any = None) -> Optional[dict]:
        """落一条 pending 候选（去重；拒绝过的同内容可重新变回 pending）。

        返回候选 dict；重复的 pending/已确认候选返回 None（调用方按"无新增"计）。
        候选不写入 ``memories``，因此注入/硬约束在任何代码路径都看不到它。

        P3 同 run 重放幂等：同一 ``origin_run_id`` 已经产过同内容候选时
        **直接返回 None**，即使那条候选后来被用户拒绝也**不复活** —— 否则
        任务重放会把用户明确忽略的候选又推回待确认队列。
        """
        content = (content or "").strip()
        uid = str(user_id).strip() if user_id is not None else ""
        if not uid or uid == "0" or not content or kind not in KINDS:
            return None
        durability = _DEFAULT_DURABILITY.get(kind, DURABILITY_STABLE)
        if durability == DURABILITY_TRANSIENT:
            return None
        cid = uuid.uuid4().hex[:12]
        now = _now_iso()
        try:
            with self._cursor() as conn:
                existing = conn.execute(
                    "SELECT * FROM memory_candidates WHERE user_id=? "
                    "AND kind=? AND content=?", (uid, kind, content)).fetchone()
                if existing and origin_run_id and \
                        str(existing["origin_run_id"] or "") == str(origin_run_id):
                    return None  # 同一 run 重放：不新增、不复活
                cur = conn.execute(
                    "INSERT OR IGNORE INTO memory_candidates "
                    "(id, user_id, kind, content, confidence, source, "
                    "source_text, status, origin_conversation_id, "
                    "origin_turn_seq, origin_run_id, origin_trace_id, "
                    "origin_actor_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (cid, uid, kind, content, float(confidence), source,
                     (source_text or "")[:120], CANDIDATE_PENDING,
                     origin_conversation_id or None, origin_turn_seq,
                     origin_run_id or None, origin_trace_id or None,
                     origin_actor_id, now))
                if cur.rowcount == 0:
                    row = conn.execute(
                        "SELECT * FROM memory_candidates WHERE user_id=? "
                        "AND kind=? AND content=?", (uid, kind, content)).fetchone()
                    if not row or row["status"] != CANDIDATE_REJECTED:
                        return None
                    # 用户之前拒绝过、这次又说了一遍：重置为 pending 候选。
                    # 带上新来源，审计才能回答"这次是哪次任务重新提出的"。
                    conn.execute(
                        "UPDATE memory_candidates SET status=?, confidence=?, "
                        "source=?, source_text=?, origin_conversation_id=?, "
                        "origin_turn_seq=?, origin_run_id=?, origin_trace_id=?, "
                        "origin_actor_id=?, created_at=?, resolved_at=NULL, "
                        "resolved_memory_id='', rejected_reason='' WHERE id=?",
                        (CANDIDATE_PENDING, float(confidence), source,
                         (source_text or "")[:120],
                         origin_conversation_id or None, origin_turn_seq,
                         origin_run_id or None, origin_trace_id or None,
                         origin_actor_id, now, row["id"]))
                    self._audit(
                        conn, memory_id=row["id"], user_id=uid,
                        action="candidate_repropose",
                        actor=_actor_label(origin_actor_id, uid),
                        reason=source, after_content=content,
                        origin_conversation_id=origin_conversation_id,
                        origin_turn_seq=origin_turn_seq,
                        origin_run_id=origin_run_id,
                        origin_trace_id=origin_trace_id,
                        origin_actor_id=origin_actor_id)
                    return dict(conn.execute(
                        "SELECT * FROM memory_candidates WHERE id=?",
                        (row["id"],)).fetchone())

                # 任务产物提出的候选留一条审计（对话抽取不写，避免审计噪声）。
                if origin_run_id:
                    self._audit(
                        conn, memory_id=cid, user_id=uid,
                        action="candidate_propose",
                        actor=_actor_label(origin_actor_id, uid),
                        reason=source, after_content=content,
                        origin_conversation_id=origin_conversation_id,
                        origin_turn_seq=origin_turn_seq,
                        origin_run_id=origin_run_id,
                        origin_trace_id=origin_trace_id,
                        origin_actor_id=origin_actor_id)
                return dict(conn.execute(
                    "SELECT * FROM memory_candidates WHERE id=?",
                    (cid,)).fetchone())
        except sqlite3.Error as e:
            logger.warning("记忆候选写入失败：%s", e)
            return None

    def add_candidates(self, user_id: Any, items: List[dict], *,
                       source: str = "chat_statement", source_text: str = "",
                       origin_conversation_id: str = "",
                       origin_turn_seq: Any = None,
                       origin_run_id: str = "",
                       origin_trace_id: str = "",
                       origin_actor_id: Any = None) -> int:
        """批量落候选，返回实际新增条数（重复计 0）。"""
        added = 0
        for item in items or []:
            rec = self.add_candidate(
                user_id, item.get("content", ""), item.get("kind", ""),
                confidence=float(item.get("confidence") or 0.8),
                source=source, source_text=source_text,
                origin_conversation_id=origin_conversation_id,
                origin_turn_seq=origin_turn_seq, origin_run_id=origin_run_id,
                origin_trace_id=origin_trace_id,
                origin_actor_id=origin_actor_id)
            if rec:
                added += 1
        return added

    def list_candidates(self, user_id: Any,
                        status: str = CANDIDATE_PENDING,
                        limit: int = 50) -> List[dict]:
        uid = str(user_id).strip() if user_id is not None else ""
        if not uid:
            return []
        try:
            with self._cursor() as conn:
                rows = conn.execute(
                    "SELECT * FROM memory_candidates WHERE user_id=? "
                    "AND status=? ORDER BY created_at DESC, id DESC LIMIT ?",
                    (uid, status, int(limit))).fetchall()
                return [dict(r) for r in rows]
        except sqlite3.Error:
            return []

    def get_candidate(self, candidate_id: str,
                      user_id: Any = None) -> Optional[dict]:
        cid = str(candidate_id or "").strip()
        if not cid:
            return None
        sql = "SELECT * FROM memory_candidates WHERE id=?"
        args: List[Any] = [cid]
        if user_id is not None:
            sql += " AND user_id=?"
            args.append(str(user_id))
        try:
            with self._cursor() as conn:
                row = conn.execute(sql, args).fetchone()
                return dict(row) if row else None
        except sqlite3.Error:
            return None

    def resolve_candidate(self, candidate_id: str, user_id: Any, status: str,
                          *, memory_id: str = "", reason: str = "") -> Optional[dict]:
        """把候选置为 confirmed/rejected，并写一条审计（拒绝也留痕）。

        并发安全：状态迁移用 ``WHERE status='pending'`` 做 CAS，两个请求
        同时确认/拒绝时只有一个能改到行；重复提交同一状态幂等返回当前行
        （不重复写审计），反向状态返回 None。
        """
        cid = str(candidate_id or "").strip()
        uid = str(user_id or "").strip()
        if not cid or not uid or status not in CANDIDATE_STATUSES:
            return None
        try:
            with self._cursor(immediate=True) as conn:
                row = conn.execute(
                    "SELECT * FROM memory_candidates WHERE id=? AND user_id=?",
                    (cid, uid)).fetchone()
                if not row:
                    return None
                if row["status"] != CANDIDATE_PENDING:
                    # 已被另一方处理：同状态幂等，异状态冲突。
                    return dict(row) if row["status"] == status else None
                cur = conn.execute(
                    "UPDATE memory_candidates SET status=?, resolved_at=?, "
                    "resolved_memory_id=?, rejected_reason=? "
                    "WHERE id=? AND user_id=? AND status=?",
                    (status, _now_iso(), memory_id or "",
                     (reason or "")[:200] if status == CANDIDATE_REJECTED else "",
                     cid, uid, CANDIDATE_PENDING))
                if cur.rowcount == 0:  # 并发竞争者先落库
                    return None
                self._audit(
                    conn, memory_id=memory_id or cid, user_id=uid,
                    action=("candidate_confirm" if status == CANDIDATE_CONFIRMED
                            else "candidate_reject"),
                    actor="user", reason=reason,
                    before_content=str(row["content"] or ""),
                    after_content=str(row["content"] or ""),
                    origin_conversation_id=str(
                        row["origin_conversation_id"] or ""),
                    origin_turn_seq=row["origin_turn_seq"],
                    origin_run_id=str(row["origin_run_id"] or ""),
                    origin_trace_id=str(row["origin_trace_id"] or ""),
                    origin_actor_id=row["origin_actor_id"])
                return dict(conn.execute(
                    "SELECT * FROM memory_candidates WHERE id=?",
                    (cid,)).fetchone())
        except sqlite3.Error as e:
            logger.warning("记忆候选状态更新失败：%s", e)
            return None

    def confirm_candidate(self, candidate_id: str, user_id: Any, *,
                          content: str = "", kind: str = "",
                          reason: str = "用户确认") -> Dict[str, Any]:
        """原子确认候选：候选状态 + 记忆事实 + 两条审计在**同一个事务**里。

        失败的两种可能都不留半截状态：
        - 记忆写入/冲突取代/任一条审计抛错 → 连接不提交，整笔回滚；
        - 并发确认/拒绝时只有一方迁移成功，另一方拿到 409 冲突码。

        返回 ``{"candidate", "memory", "idempotent"}``；失败抛
        ``CandidateResolveError``（带稳定机器码与建议 HTTP 状态码）。
        """
        cid = str(candidate_id or "").strip()
        uid = str(user_id or "").strip()
        if not cid or not uid:
            raise CandidateResolveError("CANDIDATE_NOT_FOUND", 404)
        try:
            with self._cursor(immediate=True) as conn:
                row = conn.execute(
                    "SELECT * FROM memory_candidates WHERE id=? AND user_id=?",
                    (cid, uid)).fetchone()
                if not row:
                    raise CandidateResolveError("CANDIDATE_NOT_FOUND", 404)
                if row["status"] == CANDIDATE_REJECTED:
                    raise CandidateResolveError("CANDIDATE_ALREADY_REJECTED", 409)
                if row["status"] == CANDIDATE_CONFIRMED:
                    # 重复确认幂等：返回首次确认生成的那条记忆，不新增审计。
                    mid = str(row["resolved_memory_id"] or "")
                    rec = (self._memory_row_in_conn(conn, mid) if mid else None)
                    return {"candidate": dict(row), "memory": rec,
                            "idempotent": True}
                if row["status"] != CANDIDATE_PENDING:
                    raise CandidateResolveError("CANDIDATE_STATE_CONFLICT", 409)

                text = str(content or row["content"] or "").strip()
                k = str(kind or row["kind"] or "").strip()
                if not text or k not in KINDS:
                    raise CandidateResolveError(
                        "INVALID_CANDIDATE_FIELDS", 400)

                origin = {
                    "origin_conversation_id": str(
                        row["origin_conversation_id"] or ""),
                    "origin_turn_seq": row["origin_turn_seq"],
                    "origin_run_id": str(row["origin_run_id"] or ""),
                    "origin_trace_id": str(row["origin_trace_id"] or ""),
                    "origin_actor_id": row["origin_actor_id"],
                }
                actor = _actor_label(row["origin_actor_id"], uid)
                rec = self._insert_memory(
                    conn, user_id=uid, content=text, kind=k,
                    source=str(row["source"] or "candidate_confirm"),
                    confidence=float(row["confidence"] or 0.8),
                    source_text=str(row["source_text"] or text),
                    confirmation=CONFIRM_CONFIRMED, actor=actor,
                    strict_audit=True, **origin)
                if rec is None:
                    # 已有同内容记忆（含历史 pending 行）：确认它并复用，
                    # 同样在本事务内完成，避免"记忆复用了但候选没落状态"。
                    rec = self._find_row_in_conn(conn, uid, k, text)
                    if rec is None:
                        raise CandidateResolveError(
                            "DUPLICATE_OR_INVALID", 409)
                    if rec.get("confirmation") != CONFIRM_CONFIRMED:
                        rec = self._confirm_in_conn(
                            conn, str(rec["id"]), user_id=uid,
                            reason="候选确认（复用已有记录）",
                            strict_audit=True)
                        if rec is None:
                            raise CandidateResolveError(
                                "DUPLICATE_OR_INVALID", 409)

                cur = conn.execute(
                    "UPDATE memory_candidates SET status=?, resolved_at=?, "
                    "resolved_memory_id=?, rejected_reason='' "
                    "WHERE id=? AND user_id=? AND status=?",
                    (CANDIDATE_CONFIRMED, _now_iso(), str(rec["id"]),
                     cid, uid, CANDIDATE_PENDING))
                if cur.rowcount == 0:  # 并发竞争者先落库 → 整笔回滚
                    raise CandidateResolveError("CANDIDATE_CONFLICT", 409)
                self._audit(
                    conn, memory_id=str(rec["id"]), user_id=uid,
                    action="candidate_confirm", actor="user", reason=reason,
                    before_content=str(row["content"] or ""),
                    after_content=str(rec.get("content") or text),
                    strict=True, **origin)
                cand = dict(conn.execute(
                    "SELECT * FROM memory_candidates WHERE id=?",
                    (cid,)).fetchone())
                return {"candidate": cand, "memory": rec, "idempotent": False}
        except sqlite3.Error as e:
            logger.warning("候选确认事务失败：%s", e)
            raise CandidateResolveError("MEMORY_WRITE_FAILED", 500)

    def _confirm_in_conn(self, conn, memory_id: str, *, user_id: Any = None,
                         reason: str = "用户确认",
                         strict_audit: bool = False) -> Optional[dict]:
        mid = str(memory_id or "").strip()
        if not mid:
            return None
        now = _now_iso()
        sql = ("UPDATE memories SET status=?, confirmation=?, confirmed_at=?, "
               "updated_at=?, invalidated_reason=NULL WHERE id=?")
        args: List[Any] = [STATUS_ACTIVE, CONFIRM_CONFIRMED, now, now, mid]
        if user_id is not None:
            sql += " AND user_id=?"
            args.append(str(user_id))
        cur = conn.execute(sql, args)
        if cur.rowcount == 0:
            return None
        rec = self._memory_row_in_conn(conn, mid)
        if rec:
            self._audit(conn, memory_id=mid, user_id=str(rec["user_id"]),
                        action="confirm", actor="user", reason=reason,
                        after_content=str(rec["content"] or ""),
                        strict=strict_audit,
                        origin_conversation_id=str(
                            rec["origin_conversation_id"] or ""),
                        origin_turn_seq=rec["origin_turn_seq"],
                        origin_run_id=str(rec["origin_run_id"] or ""),
                        origin_trace_id=str(rec["origin_trace_id"] or ""),
                        origin_actor_id=rec["origin_actor_id"])
        return rec

    def confirm(self, memory_id: str, *, user_id: Any = None,
                reason: str = "用户确认") -> Optional[dict]:
        """把一条 pending 记忆（历史遗留行）转为已确认，供确认路径去重时使用。"""
        mid = str(memory_id or "").strip()
        if not mid:
            return None
        try:
            with self._cursor() as conn:
                return self._confirm_in_conn(conn, mid, user_id=user_id,
                                             reason=reason)
        except sqlite3.Error as e:
            logger.warning("记忆确认失败：%s", e)
            return None

    def list_audit(self, user_id: Any, memory_id: str = "",
                   limit: int = 100, run_id: str = "") -> List[dict]:
        """审计历史（本人）；删除后的 before/after 仍可查，但不参与生成。

        ``run_id`` 过滤用 Origin 字段回答"这次任务改了什么记忆"。
        """
        uid = str(user_id).strip() if user_id is not None else ""
        if not uid:
            return []
        sql = "SELECT * FROM memory_audit WHERE user_id=?"
        args: List[Any] = [uid]
        if memory_id:
            sql += " AND memory_id=?"
            args.append(str(memory_id))
        if run_id:
            sql += " AND origin_run_id=?"
            args.append(str(run_id))
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        try:
            with self._cursor() as conn:
                return [dict(r) for r in conn.execute(sql, args).fetchall()]
        except sqlite3.Error:
            return []

    def retire(self, memory_id: str, user_id: Any = None) -> bool:
        """退休一条记忆（幂等；退休后再 list/注入均不可见）。

        ``user_id`` 给定时校验归属，防止越权改他人记忆。
        """
        return self._set_status(memory_id, STATUS_RETIRED, user_id=user_id,
                                require_active=True)

    def _set_status(self, memory_id: str, status: str, *,
                    user_id: Any = None, reason: str = "",
                    expires_at: Any = _UNSET,
                    require_active: bool = False) -> bool:
        mid = str(memory_id or "").strip()
        if not mid:
            return False
        sets = ["status=?", "updated_at=?"]
        args: List[Any] = [status, _now_iso()]
        if reason:
            sets.append("invalidated_reason=?")
            args.append(reason[:200])
        if expires_at is not _UNSET:
            sets.append("expires_at=?")
            args.append(expires_at)
        sql = f"UPDATE memories SET {', '.join(sets)} WHERE id=?"
        args.append(mid)
        if user_id is not None:
            sql += " AND user_id=?"
            args.append(str(user_id))
        if require_active:
            sql += " AND status=?"
            args.append(STATUS_ACTIVE)
        action = {STATUS_RETIRED: "retire",
                  STATUS_EXPIRED: "expire"}.get(status, "status_change")
        try:
            with self._cursor() as conn:
                # 更正/撤销也要留 before/after（表注释的既有承诺）。
                # 读取与更新在同一事务里，避免并发下审计到别的快照。
                before = self._memory_row_in_conn(conn, mid)
                cur = conn.execute(sql, args)
                ok = cur.rowcount > 0
                if ok and before:
                    self._audit(
                        conn, memory_id=mid,
                        user_id=str(before["user_id"]),
                        action=action, actor="user",
                        reason=reason or (
                            "用户撤回" if status == STATUS_RETIRED
                            else "用户标记失效"),
                        before_content=str(before["content"] or ""),
                        after_content=str(before["content"] or ""),
                        origin_conversation_id=str(
                            before["origin_conversation_id"] or ""),
                        origin_turn_seq=before["origin_turn_seq"],
                        origin_run_id=str(before["origin_run_id"] or ""),
                        origin_trace_id=str(before["origin_trace_id"] or ""),
                        origin_actor_id=before["origin_actor_id"])
            if ok:
                self.detach_memory(mid)  # 块内引用一并摘除
            return ok
        except sqlite3.Error as e:
            logger.warning("记忆状态更新失败：%s", e)
            return False

    def expire(self, memory_id: str, *, reason: str = "",
               user_id: Any = None) -> bool:
        """让记忆失效：不再注入、不再参与硬约束/推理，但保留记录供审计。"""
        return self._set_status(memory_id, STATUS_EXPIRED, user_id=user_id,
                                reason=reason or "用户标记不再适用",
                                expires_at=_now_iso(), require_active=True)

    def update(self, memory_id: str, *, user_id: Any = None,
               content: Any = None, kind: Any = None,
               expires_at: Any = _UNSET) -> Optional[dict]:
        """更正一条记忆（内容/类型/有效期）。

        更正视为用户重新确认：状态回到 active，清空失效原因。
        归属不匹配、内容重复或非法输入返回 None。
        """
        mid = str(memory_id or "").strip()
        if not mid:
            return None
        now = _now_iso()
        sets: List[str] = [
            "status=?", "updated_at=?", "invalidated_reason=NULL",
            # 更正 = 用户重新确认；历史 pending/superseded 行也回到已确认。
            "confirmation=?", "confirmed_at=COALESCE(confirmed_at, ?)",
            "superseded_by=NULL",
        ]
        args: List[Any] = [STATUS_ACTIVE, now, CONFIRM_CONFIRMED, now]
        if content is not None:
            text = str(content).strip()
            if not text:
                return None
            sets.append("content=?")
            args.append(text)
        if kind is not None:
            if kind not in KINDS:
                return None
            sets.append("kind=?")
            args.append(kind)
        if expires_at is not _UNSET:
            sets.append("expires_at=?")
            args.append(expires_at or None)
        elif content is not None or kind is not None:
            # 更正内容/类型 = 用户重新确认：清除失效时写入的到期时间
            sets.append("expires_at=NULL")
        sql = f"UPDATE memories SET {', '.join(sets)} WHERE id=?"
        args.append(mid)
        if user_id is not None:
            sql += " AND user_id=?"
            args.append(str(user_id))
        try:
            with self._cursor() as conn:
                before = self._memory_row_in_conn(conn, mid)
                if not before:
                    return None
                cur = conn.execute(sql, args)
                if cur.rowcount == 0:
                    return None
                after_text = (str(content).strip() if content is not None
                              else str(before["content"] or ""))
                # 更正留 before/after：审计能回答"改前是什么、改后是什么"。
                self._audit(
                    conn, memory_id=mid, user_id=str(before["user_id"]),
                    action="update", actor="user", reason="用户更正",
                    before_content=str(before["content"] or ""),
                    after_content=after_text,
                    origin_conversation_id=str(
                        before["origin_conversation_id"] or ""),
                    origin_turn_seq=before["origin_turn_seq"],
                    origin_run_id=str(before["origin_run_id"] or ""),
                    origin_trace_id=str(before["origin_trace_id"] or ""),
                    origin_actor_id=before["origin_actor_id"])
            rec = self.get(mid)
            if rec:
                if content is not None or kind is not None:
                    # 内容/类型变了，归属可能换块：先从旧块摘除，
                    # 否则旧块摘要会继续留着被更正掉的旧文本（旧值借摘要复活）。
                    self.detach_memory(mid)
                self.assign_block(rec)
            return rec
        except sqlite3.IntegrityError:
            # 同用户同类型同内容已存在：更正成重复项，拒绝而不是静默合并
            return None
        except sqlite3.Error as e:
            logger.warning("记忆更正失败：%s", e)
            return None

    def delete(self, memory_id: str, *, user_id: Any = None) -> bool:
        """硬删除一条记忆：行被移除，后续注入/硬约束/列表都不再可见。"""
        mid = str(memory_id or "").strip()
        if not mid:
            return False
        sql = "DELETE FROM memories WHERE id=?"
        args: List[Any] = [mid]
        if user_id is not None:
            sql += " AND user_id=?"
            args.append(str(user_id))
        try:
            with self._cursor() as conn:
                before = self._memory_row_in_conn(conn, mid)
                cur = conn.execute(sql, args)
                ok = cur.rowcount > 0
                if ok and before:
                    # 行被移除，但审计保留"遗忘前是什么"。
                    self._audit(
                        conn, memory_id=mid, user_id=str(before["user_id"]),
                        action="delete", actor="user", reason="用户遗忘",
                        before_content=str(before["content"] or ""),
                        origin_conversation_id=str(
                            before["origin_conversation_id"] or ""),
                        origin_turn_seq=before["origin_turn_seq"],
                        origin_run_id=str(before["origin_run_id"] or ""),
                        origin_trace_id=str(before["origin_trace_id"] or ""),
                        origin_actor_id=before["origin_actor_id"])
            if ok:
                self.detach_memory(mid)
            return ok
        except sqlite3.Error as e:
            logger.warning("记忆删除失败：%s", e)
            return False

    def mark_hit(self, memory_ids: List[str]) -> None:
        """注入命中计数（观测用：哪些记忆真的在被用）。失败静默。"""
        if not memory_ids:
            return
        try:
            with self._cursor() as conn:
                conn.executemany(
                    "UPDATE memories SET hit_count=hit_count+1, last_hit_at=? "
                    "WHERE id=?",
                    [(_now_iso(), mid) for mid in memory_ids])
        except sqlite3.Error as e:
            logger.debug("记忆命中计数失败：%s", e)

    def delete_user(self, user_id: Any) -> int:
        """删除某用户全部记忆（隐私/注销）。旧系统同名方法的行为对齐。"""
        try:
            with self._cursor() as conn:
                cur = conn.execute(
                    "DELETE FROM memories WHERE user_id=?", (str(user_id),))
                n = cur.rowcount or 0
                conn.execute("DELETE FROM memory_blocks WHERE user_id=?",
                             (str(user_id),))  # 块随用户一并清除
                return n
        except sqlite3.Error as e:
            logger.warning("记忆删除失败：%s", e)
            return 0

    # ------------------------------------------------------------
    # 读
    # ------------------------------------------------------------

    def get(self, memory_id: str) -> Optional[dict]:
        try:
            with self._cursor() as conn:
                row = conn.execute(
                    "SELECT * FROM memories WHERE id=?",
                    (memory_id,)).fetchone()
                return dict(row) if row else None
        except sqlite3.Error:
            return None

    def list(self, user_id: Any, kind: Optional[str] = None,
             status: str = STATUS_ACTIVE, limit: int = 50,
             strict: bool = False,
             confirmation: Optional[str] = CONFIRM_CONFIRMED) -> List[dict]:
        """列出记忆。

        - ``status='active'`` 时自动排除已到期的记录（expires_at <= now），
          避免"看着还在、其实已不参与推理"的错觉。
        - ``confirmation`` 默认只返回已确认（``confirmed``）记忆：未确认推断
          **照存但不参与注入/硬约束**；传 ``None`` 可显式读取全部（仅管理/审计用）。
        - ``strict=True``：存储不可用时抛错而不是返回空列表；硬约束检查
          依赖该模式实现"读不到就保守拒绝"。
        """
        sql = "SELECT * FROM memories WHERE user_id=? AND status=?"
        args: List[Any] = [str(user_id), status]
        if confirmation is not None:
            sql += " AND confirmation=?"
            args.append(confirmation)
        if status == STATUS_ACTIVE:
            sql += " AND (expires_at IS NULL OR expires_at='' OR expires_at>?)"
            args.append(_now_iso())
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        args.append(int(limit))
        try:
            with self._cursor() as conn:
                return [dict(r) for r in conn.execute(sql, args).fetchall()]
        except sqlite3.Error:
            if strict:
                raise
            return []

    def active_for(self, user_id: Any, limit: int = 6,
                   strict: bool = False,
                   confirmation: Optional[str] = CONFIRM_CONFIRMED) -> List[dict]:
        """活跃记忆（默认只读已确认的 —— 注入与硬约束的唯一口径）。"""
        return self.list(user_id, status=STATUS_ACTIVE, limit=limit,
                         strict=strict, confirmation=confirmation)

    # ------------------------------------------------------------
    # V2.1 划块：同主题原子记忆归块（冷层按块检索，热层仍逐条注入）
    # ------------------------------------------------------------

    # 主题词表（规则划分，零模型成本）。命中顺序即优先级：
    # 先命中更具体的主题，避免"减肥"被笼统的"饮食"抢走。
    _TOPIC_RULES = (
        ("goal", ("减脂", "减肥", "瘦身", "增肌", "控糖", "降糖", "降血压",
                  "体重", "目标", "想瘦", "健身目标")),
        ("health", ("糖尿病", "高血压", "高血脂", "痛风", "肾病", "脂肪肝",
                    "过敏", "确诊", "患有", "三高", "慢病")),
        ("exercise", ("运动", "跑步", "健身", "锻炼", "瑜伽", "游泳", "骑行",
                      "散步", "拉伸", "训练", "走步", "爬楼")),
        ("diet", ("吃", "喝", "餐", "饭", "菜", "肉", "蛋", "奶", "水果",
                  "零食", "口味", "辣", "甜", "油", "盐", "素食", "忌口",
                  "香菜", "早餐", "午餐", "晚餐", "夜宵", "食材")),
        ("routine", ("作息", "睡觉", "熬夜", "起床", "睡眠", "喝水", "抽烟",
                     "喝酒", "久坐", "早起")),
    )
    TOPIC_DEFAULT = "general"

    @classmethod
    def topic_of(cls, content: str, kind: str = "") -> str:
        """按规则给一条记忆归主题（未来 v2.2 可由 LLM 摘要时再细分）。"""
        text = str(content or "")
        for topic, words in cls._TOPIC_RULES:
            for w in words:
                if w in text:
                    return topic
        # 无关键词时按类型兜底（类型本身就是一种信号）
        return {"goal": "goal", "health": "health",
                "habit": "routine"}.get(kind, cls.TOPIC_DEFAULT)

    def assign_block(self, memory: dict) -> Optional[dict]:
        """把一条记忆挂进它所属的块（块不存在则建）。返回块 dict。"""
        if not memory:
            return None
        uid = str(memory.get("user_id") or "").strip()
        mid = str(memory.get("id") or "").strip()
        if not uid or not mid:
            return None
        topic = self.topic_of(memory.get("content", ""), memory.get("kind", ""))
        try:
            with self._cursor() as conn:
                row = conn.execute(
                    "SELECT * FROM memory_blocks WHERE user_id=? AND topic=?",
                    (uid, topic)).fetchone()
                if row:
                    ids = [x for x in str(row["memory_ids"] or "").split(",") if x]
                    if mid not in ids:
                        ids.append(mid)
                    conn.execute(
                        "UPDATE memory_blocks SET memory_ids=?, updated_at=?, "
                        "status='active' WHERE id=?",
                        (",".join(ids), _now_iso(), row["id"]))
                    bid = row["id"]
                else:
                    bid = uuid.uuid4().hex[:12]
                    conn.execute(
                        "INSERT OR IGNORE INTO memory_blocks "
                        "(id, user_id, topic, summary, memory_ids, status, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, 'active', ?, ?)",
                        (bid, uid, topic, "", mid, _now_iso(), _now_iso()))
                self._refresh_summary(conn, bid)
                return self._block_by_id(conn, bid)
        except sqlite3.Error as e:  # 划块是增益：失败不阻断写入
            logger.debug("记忆划块失败：%s", e)
            return None

    def detach_memory(self, memory_id: str) -> None:
        """记忆被退休/删除时从所属块摘除（块空了就退休该块）。"""
        mid = str(memory_id or "").strip()
        if not mid:
            return
        try:
            with self._cursor() as conn:
                rows = conn.execute(
                    "SELECT * FROM memory_blocks WHERE memory_ids LIKE ?",
                    (f"%{mid}%",)).fetchall()
                for row in rows:
                    ids = [x for x in str(row["memory_ids"] or "").split(",")
                           if x and x != mid]
                    if not ids:
                        conn.execute(
                            "UPDATE memory_blocks SET status='retired', memory_ids='', "
                            "updated_at=? WHERE id=?", (_now_iso(), row["id"]))
                    else:
                        conn.execute(
                            "UPDATE memory_blocks SET memory_ids=?, updated_at=? WHERE id=?",
                            (",".join(ids), _now_iso(), row["id"]))
                        self._refresh_summary(conn, row["id"])
        except sqlite3.Error as e:
            logger.debug("记忆摘除失败：%s", e)

    def blocks_for(self, user_id: Any, status: str = "active",
                   limit: int = 20) -> List[dict]:
        try:
            with self._cursor() as conn:
                rows = conn.execute(
                    "SELECT * FROM memory_blocks WHERE user_id=? AND status=? "
                    "ORDER BY updated_at DESC, id DESC LIMIT ?",
                    (str(user_id), status, int(limit))).fetchall()
                return [dict(r) for r in rows]
        except sqlite3.Error:
            return []

    def touch_blocks(self, block_ids: List[str]) -> None:
        if not block_ids:
            return
        try:
            with self._cursor() as conn:
                conn.executemany(
                    "UPDATE memory_blocks SET hit_count=hit_count+1, last_hit_at=? "
                    "WHERE id=?", [(_now_iso(), bid) for bid in block_ids])
        except sqlite3.Error as e:
            logger.debug("记忆块命中计数失败：%s", e)

    def _block_by_id(self, conn, block_id: str) -> Optional[dict]:
        row = conn.execute("SELECT * FROM memory_blocks WHERE id=?",
                           (block_id,)).fetchone()
        return dict(row) if row else None

    # 摘要里代表条的取法：安全相关先行（与注入优先级同口径）。
    # 冷层检索拿摘要当匹配面，摘要有代表性才召得回；先按优先级再按长度排。
    _SUMMARY_PRIORITY = {
        KIND_CONSTRAINT: 0, KIND_HEALTH: 1, KIND_GOAL: 2,
        KIND_PREFERENCE: 3, KIND_HABIT: 4,
    }
    # 单块摘要最多覆盖多少条记忆（其余以"另有 N 条"计入）
    SUMMARY_MAX_ITEMS = 8
    SUMMARY_MAX_CHARS = 240

    def _refresh_summary(self, conn, block_id: str) -> None:
        """块摘要 = 块内**代表性**记忆的要点拼接（规则版；LLM 摘要归 v2.2）。

        摘要只服务冷层检索的匹配面，必须随块内记忆变化刷新 ——
        否则块里早换了内容，检索还在拿旧摘要比对。

        2026-10-16 改（原实现按查询返回顺序取前 8 条，有两个问题）：
        1. **顺序不确定**：`SELECT ... WHERE id IN (...)` 的返回顺序无保证，
           等于随机抽 8 条 → 摘要每次刷新都可能不一样，检索行为不可复现；
        2. **长尾吃紧**：diet 这类主题词表宽的块很容易超8 条，原实现按
           数据库顺序切，第 9 条起**永久不进冷层匹配面**。
        改为「安全类优先 + 长句代表」排序取前 N，并显式记溢出条数：
        既保证过敏/慢病一定在匹配面里，也不再假装摘要=块全貌。
        """
        row = conn.execute("SELECT * FROM memory_blocks WHERE id=?",
                           (block_id,)).fetchone()
        if not row:
            return
        ids = [x for x in str(row["memory_ids"] or "").split(",") if x]
        if not ids:
            return
        marks = ",".join("?" * len(ids))
        rows = conn.execute(
            f"SELECT content, kind, status FROM memories WHERE id IN ({marks})",
            ids).fetchall()
        alive = [(r["content"], r["kind"]) for r in rows
                 if r["status"] == STATUS_ACTIVE]
        if not alive:
            return
        # 代表条：安全类优先；同优先级下长句信息更全（短的"熬夜"没信息量）
        ordered = sorted(
            alive, key=lambda x: (self._SUMMARY_PRIORITY.get(x[1], 9), -len(x[0])))
        parts = [c for c, _ in ordered[:self.SUMMARY_MAX_ITEMS]]
        overflow = len(ordered) - len(parts)
        summary = "；".join(parts)
        if overflow:
            summary += f"（另有 {overflow} 条）"
        if len(summary) > self.SUMMARY_MAX_CHARS:
            summary = summary[:self.SUMMARY_MAX_CHARS] + "…"
        conn.execute("UPDATE memory_blocks SET summary=?, updated_at=? WHERE id=?",
                     (summary, _now_iso(), block_id))

    def stats(self, user_id: Any = None) -> Dict[str, Any]:
        sql = "SELECT status, kind, COUNT(*) AS n FROM memories"
        args: List[Any] = []
        if user_id is not None:
            sql += " WHERE user_id=?"
            args.append(str(user_id))
        sql += " GROUP BY status, kind"
        out: Dict[str, Any] = {"total": 0, "active": 0, "by_kind": {}}
        try:
            with self._cursor() as conn:
                for row in conn.execute(sql, args):
                    out["total"] += row["n"]
                    if row["status"] == STATUS_ACTIVE:
                        out["active"] += row["n"]
                        out["by_kind"][row["kind"]] = \
                            out["by_kind"].get(row["kind"], 0) + row["n"]
        except sqlite3.Error:
            pass
        return out


# 模块级单例。⚠️ 运行时调用方一律经 ``memory_store`` 模块属性引用
# （extractor / injection 都写 ``from memory import store as _store;
# _store.memory_store``），测试可 monkeypatch 此属性换成临时库。
memory_store = MemoryStore()
