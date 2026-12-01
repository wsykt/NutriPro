# -*- coding: utf-8 -*-
"""记忆 V2.1：划块 + 热冷分层 + 按需检索。

纪律：本包多处有 ``except Exception`` 兜底，哨兵**不能用 pytest.fail**
（会被静默吞掉）；一律用返回值/调用记录断言。
"""

import os
import sqlite3
import tempfile

import pytest

from config.settings import settings


@pytest.fixture
def mem(tmp_path, monkeypatch):
    """临时库 + 打桩模块级单例（与既有测试同款隔离方式）。"""
    db = os.path.join(tempfile.mkdtemp(), "m.db")
    from memory import store as mstore
    inst = mstore.MemoryStore(db_path=db)
    monkeypatch.setattr(mstore, "memory_store", inst)

    import memory
    monkeypatch.setattr(memory._store, "memory_store", inst)

    from memory import extractor
    monkeypatch.setattr(extractor._store, "memory_store", inst)
    return inst


def _seed(store, uid, n=10):
    """造 n 条跨主题记忆（含不同时间/命中，便于测热层）。"""
    data = [
        ("constraint", "不吃香菜"), ("constraint", "对花生过敏"),
        ("preference", "爱吃辣"), ("preference", "喜欢清淡的汤"),
        ("goal", "正在减脂"), ("goal", "想控制血糖"),
        ("habit", "习惯早上跑步"), ("habit", "一般晚上吃得少"),
        ("health", "患有糖尿病"), ("habit", "经常熬夜"),
    ]
    recs = []
    for i in range(n):
        kind, content = data[i % len(data)]
        r = store.add(uid, f"{content}#{i}" if i >= len(data) else content, kind)
        if r:
            recs.append(r)
            store.assign_block(r)
    return recs


class TestBlocking:
    def test_topic_assignment(self, mem):
        from memory.store import MemoryStore
        assert MemoryStore.topic_of("不吃香菜", "constraint") == "diet"
        assert MemoryStore.topic_of("正在减脂", "goal") == "goal"
        assert MemoryStore.topic_of("患有糖尿病", "health") == "health"
        assert MemoryStore.topic_of("习惯早上跑步", "habit") == "exercise"
        assert MemoryStore.topic_of("经常熬夜", "habit") == "routine"
        assert MemoryStore.topic_of("一些无关的话", "preference") == "general"

    def test_block_created_and_summary(self, mem):
        r = mem.add("u1", "不吃香菜", "constraint")
        b = mem.assign_block(r)
        assert b is not None and b["topic"] == "diet"
        assert "不吃香菜" in (b["summary"] or "")

    def test_same_topic_merges(self, mem):
        # 两条都落 diet 主题（"吃"/"喝" 都是饮食词；"过敏" 会归 health 主题）
        a = mem.add("u1", "不吃香菜", "constraint")
        b = mem.add("u1", "不喝牛奶", "constraint")
        mem.assign_block(a)
        block = mem.assign_block(b)
        assert set(block["memory_ids"].split(",")) == {a["id"], b["id"]}
        assert len(mem.blocks_for("u1", status="active")) == 1

    def test_detach_on_retire(self, mem):
        a = mem.add("u1", "不吃香菜", "constraint")
        b = mem.add("u1", "不喝牛奶", "constraint")
        mem.assign_block(a)
        mem.assign_block(b)
        assert mem.retire(a["id"]) is True
        assert len(mem.blocks_for("u1")) == 1
        block = mem.blocks_for("u1")[0]
        assert block["memory_ids"] == b["id"]  # 退休的被摘掉
        mem.retire(b["id"])
        assert mem.blocks_for("u1", status="active") == []  # 块空了也退休


class TestRetrieval:
    def test_overlap_prefers_relevant(self):
        from memory.retrieval import overlap_score
        assert overlap_score("我血糖高该怎么办", "想控制血糖") > \
            overlap_score("我血糖高该怎么办", "习惯早上跑步")

    def test_select_blocks_topk(self):
        from memory.retrieval import select_blocks
        blocks = [
            {"topic": "diet", "summary": "不吃香菜；爱吃辣", "id": "b1"},
            {"topic": "exercise", "summary": "习惯早上跑步", "id": "b2"},
            {"topic": "health", "summary": "患有糖尿病", "id": "b3"},
        ]
        top = select_blocks("我有糖尿病，饮食要注意什么", blocks, top_k=2)
        assert len(top) <= 2
        assert top[0][0]["topic"] in ("health", "diet")

    def test_block_memories_priority(self):
        from memory.retrieval import block_memories, index_memories
        items = [
            {"id": "h1", "kind": "habit", "content": "熬夜"},
            {"id": "c1", "kind": "constraint", "content": "花生过敏"},
        ]
        out = block_memories({"memory_ids": "h1,c1"}, index_memories(items))
        assert out[0]["id"] == "c1"  # 禁忌排在习惯前


class TestInjectionV21:
    def test_small_memory_full_injection(self, mem, monkeypatch):
        """记忆量在 limit 内 → 全量注入（v1.1 等价路径）。"""
        _seed(mem, "u1", n=3)
        from memory import injection_block
        block = injection_block("u1", question="今天吃什么")
        assert "不吃香菜" in block and "对花生过敏" in block
        # 三条都在 → 说明没走按需检索（没丢）
        assert block.count("\n- ") == 3

    def test_hot_layer_always_injected(self, mem):
        """记忆超上限时，热层（刚沉淀的）无条件进。"""
        _seed(mem, "u1", n=10)
        fresh = mem.add("u1", "最近开始戒酒", "habit")
        mem.assign_block(fresh)
        from memory import injection_block
        block = injection_block("u1", question="帮我看看运动安排")
        assert "最近开始戒酒" in block

    def test_cold_layer_question_dependent(self, mem):
        """同一批记忆，问不同问题召回的记忆不同（按需检索真的在工作）。"""
        _seed(mem, "u1", n=10)
        from memory import injection_block
        a = injection_block("u1", question="我有糖尿病，饮食要注意什么")
        b = injection_block("u1", question="早上跑步合适吗")
        assert a != b  # 至少召回集合不同
        assert "患有糖尿病" in a

    def test_cold_zero_hit_falls_back(self, mem):
        """冷检索零命中（问题完全不相关）→ 退回全量，记忆不凭空消失。"""
        _seed(mem, "u1", n=10)
        from memory import injection_block
        block = injection_block("u1", question="zzzz 无关字符 qqqq")
        assert block.startswith("【用户长期记忆】")
        assert block.count("\n- ") >= 3

    def test_v2_off_equals_v11(self, mem, monkeypatch):
        """关掉 V2 开关 → 与 v1.1 行为一致（一键回滚）。"""
        _seed(mem, "u1", n=10)
        monkeypatch.setattr(settings, "MEMORY_V2_ENABLED", False)
        from memory import injection_block
        block = injection_block("u1", question="糖尿病饮食")
        assert block.count("\n- ") == int(settings.MEMORY_MAX_INJECT)

    def test_disabled_or_no_user(self, mem, monkeypatch):
        from memory import injection_block
        monkeypatch.setattr(settings, "MEMORY_ENABLED", False)
        assert injection_block("u1") == ""
        monkeypatch.setattr(settings, "MEMORY_ENABLED", True)
        assert injection_block(None) == ""
        assert injection_block("0") == ""

    def test_cross_user_isolation(self, mem):
        """记忆私密：A 的注入块里绝不能出现 B 的记忆。"""
        mem.add("u1", "不吃香菜", "constraint")
        b = mem.add("u2", "对芒果过敏", "constraint")
        mem.assign_block(b)
        from memory import injection_block
        block = injection_block("u1", question="过敏")
        assert "芒果" not in block


# ======================================================================
# 2026-10-16 模拟数据实测发现的三个缺口 —— 防回归锁定
#
# 背景：scripts/memory_sim_probe.py 用 28 轮真实感语料实测后暴露
# ①冷层 92% 组合零分（打分+预算双重失效，冷层从未贡献记忆）
# ②抽取器只认固定引导词，口语变体全漏
# ③块摘要取前 8 条且顺序不确定，第 9 条起永不进检索面
# 三者均已修复，以下断言按"缺口消失"来写，不是按当前实现来写。
# ======================================================================


class TestColdRetrievalRegression:
    """缺口 ①：冷层检索必须真的召回（不能只测 safety 层老样子）。"""

    # 同义/近义场景：这些在修复前**全是 0 分**（纯字面抓不到）
    SYNONYM_CASES = [
        ("血糖高能吃水果吗", "health", "患有糖尿病"),
        ("我需要控制体重吗", "goal", "正在减脂"),
        ("帮我安排下次的训练", "exercise", "早上空腹跑步三公里"),
        ("熬夜伤肝吗", "routine", "熬夜"),
    ]

    @pytest.mark.parametrize("q,topic,mem_content", SYNONYM_CASES)
    def test_synonym_question_hits_block(self, q, topic, mem_content):
        """纯同义/近义提问必须能召回到对应块（修复前恒为 0 分）。"""
        from memory.retrieval import overlap_score
        assert overlap_score(q, f"{topic} {mem_content}") > 0.0, (
            f"同义提问 {q!r} 对 [{topic}]{mem_content!r} 零召回")

    def test_english_topic_matches_chinese_question(self):
        """块主题是英文枚举 diet/health，用户说中文 —— 必须经中文标签桥接。

        修复前打分面只有 ``diet`` + 中文摘要，"菜谱"与中文饮食记录零字面关系。
        """
        from memory.retrieval import TOPIC_LABELS, overlap_score
        hay = f"diet {TOPIC_LABELS.get('diet','')} 晚上吃得少；早餐吃燕麦和鸡蛋"
        assert overlap_score("推荐个低脂菜谱", hay) > 0.0

    def test_irrelevant_question_stays_zero(self):
        """反向纪律：同义扩展不能变成无差别乱召回。"""
        from memory.retrieval import overlap_score
        assert overlap_score("今天天气如何", "diet 饮食 菜谱 晚上吃得少") == 0.0

    def test_block_memories_skips_already_injected(self):
        """exclude 必须生效：已注入的 id 要被剔除，否则冷层补的是重复内容。

        修复前固定取块内kind 优先级首条（constraint/health），而那条必然
        已被安全层全量注入 → fresh 恒空 → 冷层空转。
        """
        from memory.retrieval import block_memories
        idx = {
            "a": {"id": "a", "kind": "constraint", "content": "对花生过敏",
                  "created_at": "2026-01-01"},
            "b": {"id": "b", "kind": "habit", "content": "早上跑步",
                  "created_at": "2026-01-02"},
        }
        block = {"memory_ids": "a,b"}
        assert [m["id"] for m in block_memories(block, idx)] == ["a", "b"]
        assert [m["id"] for m in block_memories(block, idx,
                                               exclude={"a"})] == ["b"]

    def test_cold_layer_actually_contributes(self, mem, monkeypatch):
        """端到端：分层启用时，注入结果必须**随问题而异**。

        这是缺口 ① 的核心断言 —— 修复前四道探针题全部退回"安全层+热层"
        的**同一份**结果（冷层零召回，所以问题问什么都没区别）。
        注意不断言"某个具体块必进"：预算有限时高分块吃满预算是合理行为，
        真正要锁的是"按需召回按问题改变了输出"。
        """
        from memory import injection_block
        for c, k in (("对花生过敏", "constraint"), ("患有糖尿病", "health"),
                     ("患有高血压", "health"), ("正在减脂", "goal"),
                     ("正在控糖", "goal"), ("早上空腹跑步三公里", "habit"),
                     ("晚上吃得少", "habit"), ("经常游泳", "habit")):
            mem.assign_block(mem.add("u1", c, k))
        food_q = injection_block("u1", question="推荐个低脂菜谱")
        sport_q = injection_block("u1", question="帮我安排下周的训练")
        ctrl_q = injection_block("u1", question="血糖高能吃水果吗")
        assert food_q and sport_q and ctrl_q
        assert len({food_q, sport_q, ctrl_q}) == 3, (
            "三道不同问题的注入结果完全相同 → 冷层仍零召回，按需召回是摆设")

    def test_cold_layer_adds_items_beyond_safety(self, mem, monkeypatch):
        """冷层必须能注入**安全层之外**的记忆（安全层已被全量占满）。"""
        from memory import injection_block
        for c, k in (("对花生过敏", "constraint"), ("患有糖尿病", "health"),
                     ("患有高血压", "health"), ("正在控糖", "goal"),
                     ("正在减脂", "goal"), ("早上空腹跑步三公里", "habit"),
                     ("晚上吃得少", "habit"), ("经常游泳", "habit")):
            mem.assign_block(mem.add("u1", c, k))
        block = injection_block("u1", question="推荐个低脂菜谱")
        assert "习惯" in block, f"冷层未补入任何习惯类记忆：{block}"


class TestExtractorColloquialRegression:
    """缺口 ②：口语变体引导词（修复前全部漏记）。"""

    @pytest.mark.parametrize("text,kind,frag", [
        ("我经常游泳，一周三次", "habit", "游泳"),
        ("我平时都靠跑步", "habit", "跑步"),
        ("我打算减脂", "goal", "减脂"),
        ("我要控糖", "goal", "控糖"),
        ("我准备断碳", "goal", None),   # "断碳"不在词表 → 不该硬造记忆
    ])
    def test_colloquial_lead_words(self, text, kind, frag):
        from memory.extractor import extract
        got = extract(text)
        if frag is None:
            assert not got, f"{text!r} 不该抽出记忆：{got}"
            return
        assert any(it["kind"] == kind and frag in it["content"]
                   for it in got), f"{text!r} 漏记：{got}"

    def test_multi_goal_in_one_sentence(self):
        """同一句里的多个目标都要记（修复前只取首个）。"""
        from memory.extractor import extract
        kinds = {it["content"] for it in extract("我在增肌，同时控糖")}
        assert "正在增肌" in kinds and "正在控糖" in kinds

    @pytest.mark.parametrize("text", [
        "我想吃苹果", "我要吃鸡蛋", "今天天气不错哈哈哈",
        "哈哈哈好的谢谢", "你好",
    ])
    def test_no_false_positives_from_wider_lead_words(self, text):
        """放宽引导词后仍不能乱记 —— 记忆是安全面，宁缺毋滥。"""
        from memory.extractor import extract
        assert extract(text) == []


class TestBlockSummaryRegression:
    """缺口 ③：块摘要的确定性与溢出标记。"""

    def test_summary_is_deterministic(self, mem):
        """固定内容下重复刷新，摘要必须完全一致。

        修复前 ``SELECT ... WHERE id IN (...)`` 返回顺序无保证，等于随机抽
        8 条 → 摘要每次刷新都可能不同，冷层检索行为不可复现、不可测。
        """
        uid = "u1"
        contents = [f"不吃{i}" for i in
                    ("香菜", "辣", "海鲜", "羊肉", "苦瓜", "香葱", "芹菜",
                     "韭菜", "蒜", "葱")]
        bid = mem.assign_block(mem.add(uid, contents[0], "constraint"))["id"]
        for c in contents[1:]:
            mem.assign_block(mem.add(uid, c, "constraint"))
        seen = set()
        for _ in range(5):
            with mem._cursor() as conn:
                mem._refresh_summary(conn, bid)
                seen.add(conn.execute(
                    "SELECT summary FROM memory_blocks WHERE id=?",
                    (bid,)).fetchone()["summary"])
        assert len(seen) == 1, f"摘要不确定，产生 {len(seen)} 种结果"

    def test_overflow_is_marked_not_silently_dropped(self, mem):
        """超上限的条数必须显式计数，不能假装摘要= 块全貌。"""
        uid = "u1"
        bid = mem.assign_block(mem.add(uid, "不吃香菜", "constraint"))["id"]
        for i in range(12):
            mem.assign_block(mem.add(uid, f"不吃食材{i}", "constraint"))
        summary = next(b for b in mem.blocks_for(uid)
                       if b["id"] == bid)["summary"]
        assert "另有" in summary, f"溢出未标记：{summary}"

    def test_safety_items_survive_in_summary(self, mem):
        """安全类必须在摘要匹配面里（摘要排序按 kind 优先级）。"""
        uid = "u1"
        for i in range(10):
            mem.assign_block(mem.add(uid, f"习惯事项{i}", "habit"))
        bid = mem.assign_block(mem.add(uid, "对花生过敏", "constraint"))["id"]
        summary = next(b for b in mem.blocks_for(uid)
                       if b["id"] == bid)["summary"]
        assert "花生" in summary, f"过敏被挤出摘要：{summary}"
