import uuid
import os
import time
import hashlib
import hmac
import secrets
from typing import Optional, Tuple

from utils.sqlite_utils import get_conn, init_db
from config.settings import settings


class ConversationStore:

    def __init__(self):
        os.makedirs(settings.DATA_DIR, exist_ok=True)
        self.db_path = os.path.join(settings.DATA_DIR, "conversations.db")
        self.ensure_table()

    def ensure_table(self):
        init_db(
            self.db_path,
            ddl_statements=["""
                CREATE TABLE IF NOT EXISTS conversations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL,
                    user_id INTEGER,
                    message_role TEXT NOT NULL,
                    message_content TEXT NOT NULL,
                    health_snapshot TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    anon_token_hash TEXT
                )
            """],
            indexes=[
                "CREATE INDEX IF NOT EXISTS idx_conversations_conv_id ON conversations(conversation_id)",
                "CREATE INDEX IF NOT EXISTS idx_conversations_user_id ON conversations(user_id)",
            ],
        )
        # 老库升级：匿名凭证列是后加的
        try:
            conn = get_conn(self.db_path)
            try:
                conn.execute("ALTER TABLE conversations ADD COLUMN anon_token_hash TEXT")
                conn.commit()
            finally:
                conn.close()
        except Exception:
            pass  # 列已存在

    def create_conversation(self, user_id: int = 0, conv_id: str = None) -> str:
        """创建会话（兼容旧签名，只返回 id）。需要匿名凭证时用 `create_conversation_ex`。"""
        cid, _ = self.create_conversation_ex(user_id, conv_id)
        return cid

    def create_conversation_ex(self, user_id: int = 0,
                               conv_id: str = None) -> Tuple[str, Optional[str]]:
        """原子创建会话，返回 `(conversation_id, anon_token)`。

        - **归属和凭证在同一条 INSERT 里写入**，不会出现"有归属没凭证"的中间态。
        - **重复创建不覆盖**：`WHERE NOT EXISTS` 保证只有第一次真的插入；
          已存在时既不改归属、也不轮换凭证（返回的 token 为 None）。
          这一点很关键 —— 否则任何人拿同一个 conv_id 再"创建"一次，
          就能把别人的会话凭证换掉。
        - 登录会话（user_id > 0）不签发凭证。

        并发：SQLite 单写锁 + 条件插入，两个请求同时来只会有一个 rowcount=1。
        """
        if conv_id is None:
            conv_id = str(uuid.uuid4())
        token = None
        token_hash = None
        if not user_id or int(user_id) <= 0:
            token = secrets.token_urlsafe(32)
            token_hash = self._hash_token(token)

        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute(
                "INSERT INTO conversations "
                "(conversation_id, user_id, message_role, message_content, anon_token_hash) "
                "SELECT ?, ?, 'system', '对话开始', ? "
                "WHERE NOT EXISTS (SELECT 1 FROM conversations WHERE conversation_id = ?)",
                (conv_id, user_id, token_hash, conv_id))
            conn.commit()
            inserted = cur.rowcount == 1
        finally:
            conn.close()
        # 已存在 → 不签发新凭证（token 为 None），调用方据此判断"这是老会话"
        return conv_id, (token if inserted else None)

    # ---------------- 会话授权（2026-11-01） ----------------
    #
    # 为什么不能只靠 `owner_of` + "UUID 不透明"：
    #
    #   1. `owner_of` 只取 `user_id > 0` 的行 —— **匿名会话永远查不到归属**，
    #      旧逻辑于是"无归属就放行"，等于匿名会话完全不设防。
    #   2. 让匿名归属返回 0 也不够：匿名 A、B 的 owner 都是 0，**区分不了彼此**。
    #   3. UUID 不可猜是**保密性**，不是**访问控制** —— 一旦 ID 泄漏（日志、
    #      分享链接、referer），内容就能被任意人读到。
    #
    # 所以匿名会话必须有**独立凭证**：`anon_token` 与 `conversation_id` 分开，
    # 只在创建时下发一次，库里只存 hash。没有凭证的历史匿名会话不再开放读取
    # —— 宁可让老会话失效（前端提示新建），也不能让它裸奔。
    #
    # 原则是 **fail closed**：查不到归属、查询异常、缺凭证，一律拒绝。

    @staticmethod
    def _hash_token(token: str) -> str:
        return hashlib.sha256((token or "").encode("utf-8")).hexdigest()

    def issue_anon_token(self, conversation_id: str) -> Optional[str]:
        """给匿名会话签发凭证，返回明文（只此一次，库里只存 hash）。

        登录用户的会话不需要凭证（归属就是 user_id），返回 None。
        """
        conn = get_conn(self.db_path)
        try:
            cur = conn.cursor()
            cur.execute("SELECT user_id FROM conversations WHERE conversation_id = ? "
                        "ORDER BY id LIMIT 1", (conversation_id,))
            row = cur.fetchone()
            if row is None:
                return None
            if row[0] and int(row[0]) > 0:
                return None  # 登录会话不需要匿名凭证
            token = secrets.token_urlsafe(32)
            cur.execute("UPDATE conversations SET anon_token_hash = ? "
                        "WHERE conversation_id = ?", (self._hash_token(token),
                                                      conversation_id))
            conn.commit()
            return token
        finally:
            conn.close()

    def discard_conversation(self, conversation_id: str,
                             anon_token: Optional[str] = None) -> bool:
        """删掉一个"**本请求创建、且还没产出任何内容**"的匿名会话。

        场景：chat 预创建了会话、准备把凭证随响应下发，但生成过程抛异常。
        会话已入库、凭证却没人拿到 —— 用户读不到也删不掉，成了孤儿。

        ⚠️ **不能只凭"是匿名会话"就删**（2026-11-01 修）。并发场景下：
           A 创建成功正在生成，B 用同一个 conv_id 创建失败，B 的异常分支
           如果无脑删，会把 A 的会话干掉。所以加三道闸门：

          1. 必须是匿名会话（登录会话不归这里管）
          2. 传了 token 就必须 hash 匹配 —— 证明"这是我创建的那一个"
          3. `has_content=True` 时拒绝删除 —— 已经有有效内容了，不能清

        参数都给了才删得掉；调用方少给一个就是"更保守"，不会误删。
        """
        # 归属校验 + 内容检查 + 删除，尽量收进同一个写事务。
        #
        # 注意一个**已知残余窗口**：turn_store 与 conversations 是两个库文件，
        # SQLite 做不到跨库事务。所以"查有没有轮次"这一步天然在事务之外 ——
        # 极端情况下可能在"查完 → 删"之间刚写进一条 assistant 轮次，导致误删。
        #
        # 当前取舍：BEGIN IMMEDIATE 先拿写锁（挡住 conversations 的并发写），
        # 内容检查紧随其后，窗口缩到最小；彻底解决需要给会话加生命周期状态
        # （deleting/active）或改成延迟清理，那是更大的改动，本轮不做。
        conn = get_conn(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")   # 立即拿写锁
            # 查库判断"有没有内容"，不信调用方传的参数
            if self._has_content(conversation_id):
                conn.rollback()
                return False
            cur = conn.cursor()
            cur.execute("SELECT user_id, anon_token_hash FROM conversations "
                        "WHERE conversation_id = ? ORDER BY id LIMIT 1",
                        (conversation_id,))
            row = cur.fetchone()
            if row is None:
                conn.rollback()
                return False
            owner, token_hash = row[0], row[1]
            # 只清匿名会话
            if owner and int(owner) > 0:
                conn.rollback()
                return False
            # 凭证**必须给且必须对**。
            #
            # ⚠️ 这里曾经写成 `if anon_token is not None:` —— 不传凭证就跳过校验，
            # 等于"少给参数反而更容易删掉"，和注释里"少给参数更保守"完全相反。
            # 隔离复现：`discard_conversation(id)` 返回 True，会话真的被删。
            # 内部函数也不能留这种"缺省即放行"的分支。
            if not anon_token:
                conn.rollback()
                return False
            if not token_hash or not hmac.compare_digest(
                    self._hash_token(anon_token), token_hash):
                conn.rollback()
                return False
            cur.execute("DELETE FROM conversations WHERE conversation_id = ? "
                        "AND (user_id IS NULL OR user_id = 0)", (conversation_id,))
            deleted = cur.rowcount > 0
            conn.commit()
            return deleted
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _has_content(self, conversation_id: str) -> bool:
        """该会话是否已经有 assistant 轮次（= 用户真的能读到东西）。

        查的是 turn_store 的库，与 conversations 不是同一个文件，
        所以做不到跨库同事务；这里的取舍是：**宁可少删，不可错删** ——
        查出来有内容就不删，查不出来（异常）也按"有内容"处理。
        """
        try:
            from conversation.turn_store import store as _ts
            turns = _ts.list_all(conversation_id) or []
            return any((t.get("role") == "assistant") for t in turns)
        except Exception:
            return True

    def exists(self, conversation_id: str) -> bool:
        """会话是否已入库。用于区分"新建"与"续写"：新建不该被授权拦住。"""
        conn = get_conn(self.db_path)
        try:
            row = conn.execute("SELECT 1 FROM conversations WHERE conversation_id = ? LIMIT 1",
                               (conversation_id,)).fetchone()
            return row is not None
        finally:
            conn.close()

    def authorize(self, conversation_id: str, user_id, anon_token=None) -> Tuple[bool, str]:
        """判断调用者能否访问该会话。返回 (是否允许, 拒绝原因)。

        | 会话类型 | 通过条件 |
        |---|---|
        | 登录用户会话（owner > 0） | `user_id == owner` |
        | 匿名会话（owner 为 0/空） | 提供了 `anon_token` 且 hash 匹配 |
        | 历史匿名会话（没有 token hash） | **拒绝**，提示新建会话 |
        | 归属查询异常 | **拒绝**（不再"降级放行"） |
        """
        try:
            conn = get_conn(self.db_path)
            try:
                cur = conn.cursor()
                cur.execute("SELECT user_id, anon_token_hash FROM conversations "
                            "WHERE conversation_id = ? ORDER BY id LIMIT 1",
                            (conversation_id,))
                row = cur.fetchone()
            finally:
                conn.close()
        except Exception as e:
            # 查询失败不能当"没有归属"处理 —— 那是把故障变成放行
            return False, f"归属查询失败：{type(e).__name__}"

        if row is None:
            return False, "会话不存在"

        owner, token_hash = row[0], row[1]
        if owner and int(owner) > 0:
            if user_id is None:
                return False, "缺少调用者身份"
            if int(owner) != int(user_id):
                return False, "无权访问该会话"
            return True, ""

        # 匿名会话
        if not token_hash:
            return False, "该匿名会话没有访问凭证，请新建会话"
        if not anon_token:
            return False, "缺少匿名会话凭证"
        if not hmac.compare_digest(self._hash_token(anon_token), token_hash):
            return False, "匿名会话凭证不匹配"
        return True, ""

    def owner_of(self, conversation_id: str):
        """返回会话归属的用户 id（无人归属返回 None）。

        只有 ``create_conversation`` 的那一行带真实 user_id；后续消息行一律
        写 0（见 ``add_message``）。所以取"第一条 user_id > 0 的行"。
        用途：对话回溯端点的归属校验（防越权读他人会话）。
        """
        conn = get_conn(self.db_path)
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT user_id FROM conversations WHERE conversation_id = ? "
                "AND user_id > 0 ORDER BY id LIMIT 1",
                (conversation_id,))
            row = cursor.fetchone()
            return row[0] if row else None
        finally:
            conn.close()

    def add_message(self, conversation_id: str, role: str, content: str, health_snapshot: str = ""):
        _t0 = time.perf_counter()
        conn = get_conn(self.db_path)
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO conversations (conversation_id, user_id, message_role, message_content, health_snapshot) VALUES (?, ?, ?, ?, ?)",
            (conversation_id, 0, role, content, health_snapshot)
        )
        conn.commit()
        conn.close()
        # 延迟分段：写库耗时必须单独可见，否则只能看到"总耗时"而不知道慢在写库。
        try:
            from observability.trace import note_stage_ms
            note_stage_ms(persist_ms=(time.perf_counter() - _t0) * 1000)
        except Exception:  # pragma: no cover - 观测不得影响业务
            pass

    def get_context(self, conversation_id: str, max_messages: int = 6) -> list:
        conn = get_conn(self.db_path)
        cursor = conn.cursor()
        cursor.execute(
            "SELECT message_role, message_content FROM conversations WHERE conversation_id = ? ORDER BY created_at DESC LIMIT ?",
            (conversation_id, max_messages)
        )
        rows = cursor.fetchall()
        conn.close()
        return [{"role": row[0], "content": row[1]} for row in reversed(rows)]

    def close_conversation(self, conversation_id: str, status: str = "resolved"):
        conn = get_conn(self.db_path)
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO conversations (conversation_id, user_id, message_role, message_content) VALUES (?, ?, ?, ?)",
            (conversation_id, 0, "system", f"对话结束，状态：{status}")
        )
        conn.commit()
        conn.close()


store = ConversationStore()