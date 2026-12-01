# -*- coding: utf-8 -*-
"""会话访问控制（docs/99 N1 收尾，2026-11-01）。

这一组钉的是"**拿到别人的 conversation_id 也读不到、也续不上**"。

背景：旧逻辑有两个致命假设 ——
  1. `owner_of()` 只取 `user_id > 0` 的行，**匿名会话永远查不到归属**，
     于是"无归属就放行"，匿名会话完全不设防；
  2. "UUID 不可猜"被当成访问控制。它是**保密性**，不是**访问控制** ——
     ID 一旦从日志/分享链接/referer 泄漏，内容就能被任意人读到。

修法不是"让匿名归属返回 0"（匿名 A、B 的 owner 都是 0，区分不了彼此），
而是给匿名会话**独立凭证**：`anon_token` 与 `conversation_id` 分开下发，
库里只存 hash。原则是 **fail closed**：缺凭证、无归属、查询异常一律拒绝。
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from config.settings import settings  # noqa: E402


@pytest.fixture()
def store(tmp_path, monkeypatch):
    """每个用例一个独立库，不碰真实 conversations.db。"""
    monkeypatch.setattr(settings, "DATA_DIR", str(tmp_path), raising=False)
    from conversation.store import ConversationStore
    return ConversationStore()


# ---------------------------------------------------------------- 登录用户

def test_owner_can_read(store):
    conv = store.create_conversation(user_id=42)
    ok, why = store.authorize(conv, 42)
    assert ok, why


def test_other_user_cannot_read(store):
    conv = store.create_conversation(user_id=42)
    ok, why = store.authorize(conv, 43)
    assert not ok
    assert "无权" in why


def test_missing_identity_cannot_read(store):
    """登录会话不传 user_id → 拒绝（旧逻辑这里是放行的）。"""
    conv = store.create_conversation(user_id=42)
    ok, why = store.authorize(conv, None)
    assert not ok
    assert "缺少调用者身份" in why


# ---------------------------------------------------------------- 匿名会话

def test_anonymous_without_token_rejected(store):
    """新建的匿名会话有凭证，但**不提供**时仍拒绝。"""
    conv = store.create_conversation(user_id=0)
    ok, why = store.authorize(conv, 0, None)
    assert not ok
    assert "缺少匿名会话凭证" in why


def test_legacy_anonymous_without_hash_rejected(store):
    """**历史数据**里的匿名会话（没有 token hash）不再开放读取 —— 提示新建。

    改造后新建的匿名会话一定带 hash，所以这条只能用直接插入来模拟旧库。
    """
    from utils.sqlite_utils import get_conn
    conn = get_conn(store.db_path)
    try:
        conn.execute(
            "INSERT INTO conversations "
            "(conversation_id, user_id, message_role, message_content) "
            "VALUES ('legacy-conv', 0, 'system', '对话开始')")
        conn.commit()
    finally:
        conn.close()
    ok, why = store.authorize("legacy-conv", 0, None)
    assert not ok
    assert "没有访问凭证" in why


def test_anonymous_with_token_allowed(store):
    conv = store.create_conversation(user_id=0)
    token = store.issue_anon_token(conv)
    assert token
    ok, why = store.authorize(conv, 0, token)
    assert ok, why


def test_forged_token_rejected(store):
    conv = store.create_conversation(user_id=0)
    store.issue_anon_token(conv)
    ok, why = store.authorize(conv, 0, "forged-token")
    assert not ok
    assert "不匹配" in why


def test_anonymous_sessions_are_isolated(store):
    """**核心反例**：匿名 A 的凭证打不开匿名 B。

    这正是"让匿名归属返回 0"解决不了的问题 —— 两者 owner 都是 0。
    """
    a = store.create_conversation(user_id=0)
    b = store.create_conversation(user_id=0)
    ta = store.issue_anon_token(a)
    tb = store.issue_anon_token(b)
    assert ta != tb
    assert store.authorize(a, 0, ta)[0]
    assert store.authorize(b, 0, tb)[0]
    # 交叉访问必须失败
    ok, why = store.authorize(b, 0, ta)
    assert not ok, "匿名 A 的凭证打开了 B"
    assert "不匹配" in why


def test_anonymous_session_needs_token_even_when_logged_in(store):
    """登录用户打开匿名会话：**凭 token 可以，凭 user_id 不行**。

    匿名凭证是 bearer token —— 谁持有谁可访问（和分享链接同性质）。
    所以：
      - 只带 user_id=42、不带 token → 拒绝（user_id 不是匿名会话的凭证）
      - 带上正确的 anon_token → 允许（他确实持有该凭证）

    这也是"凭证与 conversation_id 分开"的意义：token 可以放 header，
    不必进 URL 和日志。
    """
    conv = store.create_conversation(user_id=0)
    token = store.issue_anon_token(conv)

    ok, why = store.authorize(conv, 42, None)
    assert not ok, "登录用户凭 user_id 就打开了匿名会话"
    assert "缺少匿名会话凭证" in why

    ok, why = store.authorize(conv, 42, token)
    assert ok, f"持有正确凭证仍被拒：{why}"


def test_anon_token_not_issued_for_logged_in(store):
    conv = store.create_conversation(user_id=42)
    assert store.issue_anon_token(conv) is None


# ---------------------------------------------------------------- 故障与边界

def test_unknown_conversation_rejected(store):
    ok, why = store.authorize("no-such-conv", 1)
    assert not ok
    assert "不存在" in why


def test_query_failure_rejected_not_allowed(store, monkeypatch):
    """归属查询异常 → 拒绝，不能降级放行。

    旧逻辑是 `except: logger.warning(...); owner = None` → 继续往下走，
    等于"数据库挂了 = 谁都能看"。
    """
    conv = store.create_conversation(user_id=42)

    def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr("conversation.store.get_conn", boom)
    ok, why = store.authorize(conv, 42)
    assert not ok, "查询异常被当成了放行"
    assert "查询失败" in why


def test_exists_distinguishes_new_and_existing(store):
    """新建会话不该被授权拦住，已入库的才校验。"""
    assert not store.exists("brand-new")
    conv = store.create_conversation(user_id=42)
    assert store.exists(conv)


class TestConcurrentCreate:
    """并发创建同一 conv_id：**只能有一个创建成功**。

    `WHERE NOT EXISTS` 本身不是并发安全的证明 —— 它只是让"检查 + 插入"
    在一条语句里完成，真正的原子性来自 SQLite 的写锁。
    这里用多线程真的去抢，验证失败方拿不到凭证。
    """

    def test_only_one_wins(self, store):
        import threading
        results = []
        lock = threading.Lock()

        def worker():
            try:
                r = store.create_conversation_ex(0, "race-conv")
            except Exception as e:          # 数据库忙也算"没抢到"
                r = ("race-conv", None, type(e).__name__)
            with lock:
                results.append(r)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        tokens = [r[1] for r in results if len(r) >= 2 and r[1]]
        assert len(tokens) == 1, f"应当只有 1 个拿到凭证，实际 {len(tokens)}：{tokens}"
        # 拿不到凭证的一方**不能**绕过授权
        conv = "race-conv"
        ok, why = store.authorize(conv, 0, "guess-token")
        assert not ok

    def test_repeat_create_does_not_rotate(self, store):
        """重复"创建"不能换掉已有凭证 —— 否则任何人都能顶掉别人的会话。"""
        conv, token = store.create_conversation_ex(0, "fixed-id")
        assert token
        for _ in range(3):
            again, tok2 = store.create_conversation_ex(0, "fixed-id")
            assert again == conv
            assert tok2 is None, "重复创建不该再签发凭证"
        # 原凭证仍然有效
        assert store.authorize(conv, 0, token)[0]


class TestConcurrentCreate:
    """并发创建同一 conv_id：**只能有一个创建成功**。

    `WHERE NOT EXISTS` 本身不是并发安全的证明 —— 它只是让"检查 + 插入"
    在一条语句里完成，真正的原子性来自 SQLite 的写锁。
    这里用多线程真的去抢，验证失败方拿不到凭证。
    """

    def test_only_one_wins(self, store):
        import threading
        results = []
        lock = threading.Lock()

        def worker():
            try:
                r = store.create_conversation_ex(0, "race-conv")
            except Exception as e:          # 数据库忙也算"没抢到"
                r = ("race-conv", None, type(e).__name__)
            with lock:
                results.append(r)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        tokens = [r[1] for r in results if len(r) >= 2 and r[1]]
        assert len(tokens) == 1, f"应当只有 1 个拿到凭证，实际 {len(tokens)}：{tokens}"
        # 拿不到凭证的一方**不能**绕过授权
        conv = "race-conv"
        ok, why = store.authorize(conv, 0, "guess-token")
        assert not ok

    def test_repeat_create_does_not_rotate(self, store):
        """重复"创建"不能换掉已有凭证 —— 否则任何人都能顶掉别人的会话。"""
        conv, token = store.create_conversation_ex(0, "fixed-id")
        assert token
        for _ in range(3):
            again, tok2 = store.create_conversation_ex(0, "fixed-id")
            assert again == conv
            assert tok2 is None, "重复创建不该再签发凭证"
        # 原凭证仍然有效
        assert store.authorize(conv, 0, token)[0]


class TestDiscardOrphan:
    """预创建但没交付出去的会话要能清掉。

    场景：chat 预建会话 → 生成抛异常 → 用户没拿到凭证。
    不清的话库里会留一个"谁也打不开"的孤儿（没有凭证读不到，也没有接口删）。
    """

    def test_discard_requires_token(self, store):
        """缺凭证直接拒绝（P0，2026-11-01 修）。

        之前是 `if anon_token is not None:` —— 不传凭证就跳过校验，
        等于"少给参数反而更容易删掉"，和注释里"少给参数更保守"完全相反。
        """
        conv, token = store.create_conversation_ex(0)
        assert store.discard_conversation(conv) is False, '缺凭证不该删得掉'
        assert store.exists(conv)
        assert store.discard_conversation(conv, 'wrong') is False
        assert store.exists(conv)
        assert store.discard_conversation(conv, token) is True
        assert not store.exists(conv)
        # 删掉之后凭证也不该能用
        assert not store.authorize(conv, 0, token)[0]

    def test_discard_does_not_touch_logged_in(self, store):
        conv = store.create_conversation(user_id=42)
        assert store.discard_conversation(conv) is False, "登录会话不该被匿名清理误删"
        assert store.exists(conv)

    def test_concurrent_failure_cannot_delete_winner(self, store):
        """并发创建失败方**不能**删掉成功方的会话。

        场景：A 创建成功正在生成，B 用同一个 conv_id 创建失败（拿不到 token），
        B 的异常分支如果无脑删，就把 A 的会话干掉了。所以必须凭 token 匹配。
        """
        # 失败方手里只有一个"猜的"token
        conv2, tok2 = store.create_conversation_ex(0, "shared-id-2")
        assert store.discard_conversation(conv2, "wrong-token") is False
        assert store.exists(conv2), "错凭证不该删得掉"
        assert store.discard_conversation(conv2, tok2) is True, "持正确凭证才删得掉"

    def test_discard_refuses_when_content_exists(self, store, monkeypatch):
        """已经产生有效内容的会话，失败清理不该动它。

        **是否"有内容"由 store 查库判断**，不信调用方传参 ——
        调用方可能刚好在"生成完、还没返回"时失败，删掉就把能读的会话抹了。
        """
        from conversation.turn_store import TurnStore
        import conversation.turn_store as ts_mod
        ts = TurnStore(db_path=str(Path(store.db_path).parent / "turns_discard.db"))
        monkeypatch.setattr(ts_mod, "store", ts)

        conv, tok = store.create_conversation_ex(0)
        ts.append(conv, "user", "问")
        ts.append(conv, "assistant", "答")
        assert store.discard_conversation(conv, tok) is False, "有内容不该删"
        assert store.exists(conv)


class TestDiscardOrphan:
    """预创建但没交付出去的会话要能清掉。

    场景：chat 预建会话 → 生成抛异常 → 用户没拿到凭证。
    不清的话库里会留一个"谁也打不开"的孤儿（没有凭证读不到，也没有接口删）。
    """

    def test_discard_with_token_succeeds(self, store):
        conv, token = store.create_conversation_ex(0)
        assert store.exists(conv)
        assert store.discard_conversation(conv, token) is True
        assert not store.exists(conv)
        # 删掉之后凭证也不该能用
        assert not store.authorize(conv, 0, token)[0]

    def test_discard_does_not_touch_logged_in(self, store):
        conv = store.create_conversation(user_id=42)
        assert store.discard_conversation(conv) is False, "登录会话不该被匿名清理误删"
        assert store.exists(conv)
