# -*- coding: utf-8 -*-
"""TurnStore（回答存档+标号+多分支）单元测试。

验证 Task #81 骨架的三件事：
1. 标号：每次 append 在同一会话内单调递增、稳定、不回收；
2. 多分支：同一 parent_seq 下的并行 branch_label 被正确识别为分叉点；
3. 路径回溯：get_path_to 能从任意轮回到根。
"""
import os
import tempfile

from conversation.turn_store import TurnStore


def _new_store():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    os.remove(path)  # 让 TurnStore 自己建库
    return TurnStore(db_path=path), path


class TestLabeling:
    def test_seq_monotonic_per_conversation(self):
        store, path = _new_store()
        try:
            s1 = store.append("c1", "user", "你好")
            s2 = store.append("c1", "assistant", "你好，需要什么帮助？", capability="qa")
            s3 = store.append("c1", "user", "帮我订食谱", capability="diet")
            assert (s1, s2, s3) == (1, 2, 3)
            # 标号稳定：再读仍是 #3
            assert store.get("c1", 3)["seq"] == 3
            assert store.label(3) == "#3"
        finally:
            os.remove(path)

    def test_two_conversations_independent(self):
        store, path = _new_store()
        try:
            assert store.append("cA", "user", "A1") == 1
            assert store.append("cB", "user", "B1") == 1  # 不同会话各自从 1 起
            assert store.append("cA", "user", "A2") == 2
        finally:
            os.remove(path)


class TestBranching:
    def test_fork_detected(self):
        store, path = _new_store()
        try:
            # 根：用户问；主线回答 #2；然后用户在 #2 之后分叉成两条
            root = store.append("c", "user", "我想吃清淡点")
            main_ans = store.append("c", "assistant", "给你一份蒸菜谱",
                                    capability="diet", parent_seq=root, branch_label="main")
            # 主线下继续
            store.append("c", "user", "再来个汤", parent_seq=main_ans, branch_label="main")
            # 并行支线：从同一回答 #2 分叉
            store.append("c", "assistant", "换一份凉拌谱",
                         capability="diet", parent_seq=main_ans, branch_label="b1")
            branches = store.list_branches("c")
            assert main_ans in branches
            assert branches[main_ans] == ["b1", "main"]
        finally:
            os.remove(path)

    def test_next_branch_label_auto(self):
        store, path = _new_store()
        try:
            root = store.append("c", "user", "hi")
            a = store.append("c", "assistant", "主线", parent_seq=root, branch_label="main")
            # 主线 child of a 已占 main
            store.append("c", "user", "追问", parent_seq=a, branch_label="main")
            assert store.next_branch_label("c", a) == "b1"
            store.append("c", "assistant", "支线1", parent_seq=a, branch_label="b1")
            assert store.next_branch_label("c", a) == "b2"
        finally:
            os.remove(path)


class TestPathAndPurge:
    def test_get_path_to_root(self):
        store, path = _new_store()
        try:
            r = store.append("c", "user", "开始")
            a1 = store.append("c", "assistant", "答1", parent_seq=r, branch_label="main")
            u2 = store.append("c", "user", "追问", parent_seq=a1, branch_label="main")
            a2 = store.append("c", "assistant", "答2", parent_seq=u2, branch_label="main")
            chain = store.get_path_to("c", a2)
            assert [t["seq"] for t in chain] == [r, a1, u2, a2]
            assert chain[0]["parent_seq"] is None
        finally:
            os.remove(path)

    def test_purge(self):
        store, path = _new_store()
        try:
            store.append("c", "user", "x")
            store.append("c", "assistant", "y")
            assert store.purge_conversation("c") == 2
            assert store.list_all("c") == []
        finally:
            os.remove(path)


class TestConcurrentAppend:
    """并发 append 不能撞 UNIQUE(conversation_id, seq)。

    背景：seq 分配原是「SELECT MAX+1 再 INSERT」两步，两个连接同时读到
    同一个 MAX 就会插同一个 seq → IntegrityError → 整次存档 500。
    FastAPI 线程池与并行能力分发都会真的并发，不是理论风险。
    旧实现实测：8 线程 × 5 次，7 个线程撞 UNIQUE，只成功发出 1 个序号。

    关于注入无 WAL 连接：本测试环境（沙箱化 temp 目录）下 WAL 模式
    随连接快速开关会直接 "database is locked"，无法复现竞争窗口，
    故注入一个只带 busy_timeout 的普通 journal 连接 —— 竞争行为与
    生产环境同构（生产是 WAL，BEGIN IMMEDIATE 同样成立）。
    """

    def test_parallel_appends_get_unique_seqs(self, monkeypatch):
        import sqlite3
        import threading

        import conversation.turn_store as ts_mod

        def _no_wal_conn(db_path, busy_timeout_ms=5000):
            conn = sqlite3.connect(db_path)
            conn.execute(f"PRAGMA busy_timeout={busy_timeout_ms}")
            return conn

        monkeypatch.setattr(ts_mod, "get_conn", _no_wal_conn)

        store, path = _new_store()
        # ensure_table 已把库文件持久切成 WAL 模式；本测试环境（沙箱化 temp
        # 目录）下 WAL 库的并发连接不可写（"attempt to write a readonly
        # database"）。切回 DELETE 日志模式后再注入无 WAL 连接，
        # 让竞争窗口真实暴露（BEGIN IMMEDIATE 在两种日志模式下都成立）。
        _sw = sqlite3.connect(path)
        try:
            _sw.execute("PRAGMA journal_mode=DELETE")
        finally:
            _sw.close()
        try:
            n_threads, per_thread = 8, 5
            results, errors = [], []
            barrier = threading.Barrier(n_threads)

            def worker(tid):
                try:
                    barrier.wait()  # 尽量同时开跑，压缩竞争窗口
                    for i in range(per_thread):
                        results.append(store.append("cRace", "user", f"t{tid}-{i}"))
                except Exception as e:  # noqa: BLE001
                    errors.append(e)

            threads = [threading.Thread(target=worker, args=(t,)) for t in range(n_threads)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            assert not errors, f"并发 append 抛异常: {errors[:3]}"
            assert len(results) == n_threads * per_thread
            # 序号必须两两不同（撞 UNIQUE 会既抛异常又丢行）
            assert len(set(results)) == len(results)
            assert sorted(results) == list(range(1, n_threads * per_thread + 1))
            # 行数与序号数一致：没有静默丢失
            assert len(store.list_all("cRace")) == n_threads * per_thread
        finally:
            os.remove(path)
