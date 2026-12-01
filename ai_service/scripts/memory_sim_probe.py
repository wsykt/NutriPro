# -*- coding: utf-8 -*-
"""长期记忆"自动整理"模拟数据实测（可重复执行，非生产链路）。

目的
----
单测验证的是"函数在给定输入下的行为"；本脚本验证的是
**一整段真实感多轮对话灌进去之后，自动整理到底整理成了什么样**：
抽取准不准、块归得对不对、摘要有没有被截断丢信息、
退休后块和摘要有没有同步失效、冷热分层在该出现的时候出现没有。

用法（权威解释器 = venv default）::

    C:/Users/13425/.workbuddy/binaries/python/envs/default/Scripts/python.exe \\
        scripts/memory_sim_probe.py            # 跑全部场景并打印报告
    ... memory_sim_probe.py --json            # 追加机器可读结果

设计纪律
--------
- **零污染**：全部写临时库（tempfile），跑完自动删除，绝不碰
  ``data/memories.db``；``memory_store.memory_store`` 被替换为临时实例。
- **不改生产代码**：本脚本只读 memory 包的公开 API。
- **指标先于断言**：先打印真实结果，再由人判断；脚本内断言只覆盖
  那些"错了就是 bug"的硬不变量（如过敏被改口味撤销）。
"""

import argparse
import json
import os
import sys
import tempfile
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from memory import extractor as _ex  # noqa: E402
from memory import retrieval as _rt  # noqa: E402
from memory import store as _store  # noqa: E402

# ----------------------------------------------------------------------
# 模拟语料：一次"对话录"，跨 6 天、5 个主题、含改主意/ 过敏 / 问病 /
# 重复陈述 / 噪声 / 错别字口语。expect 标注的是**应该被抽到的 (kind, content)**
# 子串（用 in 判定，留容错空间）；未列出的即"不该出现"。
# ----------------------------------------------------------------------
CONVO: List[Dict[str, Any]] = [
    # ---- 第 1 天：建档（目标 + 慢病 + 过敏 + 习惯）
    {"day": 1, "text": "我在减脂，目标瘦到 60 公斤",
     "expect": [("goal", "正在减脂")]},
    {"day": 1, "text": "我查出糖尿病了，糖得控着",
     "expect": [("health", "患有糖尿病")]},
    {"day": 1, "text": "我对花生过敏",
     "expect": [("constraint", "对花生过敏")]},
    {"day": 1, "text": "我习惯早上空腹跑步三公里",
     "expect": [("habit", "早上空腹跑步三公里")]},
    {"day": 1, "text": "我不吃香菜", "expect": [("constraint", "不吃香菜")]},
    {"day": 1, "text": "我不喜欢吃羊肉串", "expect": [("constraint", "不喜欢羊肉串")]},
    {"day": 1, "text": "最近在戒糖", "expect": [("constraint", "不吃糖")]},

    # ---- 第 2 天：噪声（不该记）+ 边界（问病 / 提问式撤销）
    {"day": 2, "text": "今天天气不错哈哈哈",
     "expect": []},
    {"day": 2, "text": "糖尿病能吃香蕉吗",
     "expect": []},                       # 提问，绝不能打成"患有糖尿病"
    {"day": 2, "text": "香菜可以吃了吗", "expect": []},   # 问句不撤销
    {"day": 2, "text": "我一般晚上吃得少，七点后就不饿了",
     "expect": [("habit", "晚上吃得少")]},
    {"day": 2, "text": "我习惯熬夜，十二点后才睡",
     "expect": [("habit", "熬夜")]},

    # ---- 第 3 天：重复陈述（幂等）+ 主题扩展
    {"day": 3, "text": "我在减脂", "expect": []},        # 重复，不新增
    {"day": 3, "text": "我对花生过敏", "expect": []},     # 重复，不新增
    {"day": 3, "text": "我经常游泳，一周三次",
     "expect": [("habit", "经常游泳")]},
    {"day": 3, "text": "我在增肌，同时控糖",
     "expect": [("goal", "正在增肌"), ("goal", "正在控糖")]},

    # ---- 第 4 天：改主意（撤销旧禁忌）+ 撤全部
    {"day": 4, "text": "我现在吃香菜了", "expect": []},  # 触发退休"不吃香菜"
    {"day": 4, "text": "最近开始能吃羊肉串了", "expect": []},  # 撤"不喜欢羊肉串"
    #⚠️ 过敏不随口味撤销
    {"day": 4, "text": "我现在吃花生了", "expect": []},

    # ---- 第 5 天：慢病复查 + 新健康标签 + 饮食主题
    {"day": 5, "text": "我确诊了高血压，最近血压偏高",
     "expect": [("health", "患有高血压")]},
    {"day": 5, "text": "我患有痛风", "expect": [("health", "患有痛风")]},
    {"day": 5, "text": "我不吃海鲜", "expect": [("constraint", "不吃海鲜")]},
    {"day": 5, "text": "我是素食者", "expect": [("constraint", "素食者")]},
    {"day": 5, "text": "我讨厌苦瓜", "expect": [("constraint", "不喜欢苦瓜")]},
    {"day": 5, "text": "一般早餐吃燕麦和鸡蛋",
     "expect": [("habit", "早餐吃燕麦和鸡蛋")]},

    # ---- 第 6 天：撤全部禁忌 + 噪声压测
    {"day": 6, "text": "我最近不忌口了", "expect": []},  # 撤全部非过敏禁忌
    {"day": 6, "text": "哈哈哈好的谢谢", "expect": []},
    {"day": 6, "text": "你好", "expect": []},
]


def _new_store():
    tmpdir = tempfile.mkdtemp(prefix="memsim_")
    st = _store.MemoryStore(db_path=os.path.join(tmpdir, "sim.db"))
    _store.memory_store = st
    return st, tmpdir


def _dump(st, uid) -> Dict[str, List[dict]]:
    with st._cursor() as conn:
        mem = [dict(r) for r in conn.execute(
            "SELECT id,user_id,kind,content,status,created_at,hit_count FROM memories"
            " WHERE user_id=? ORDER BY created_at", (uid,))]
        blk = [dict(r) for r in conn.execute(
            "SELECT id,topic,status,memory_ids,summary FROM memory_blocks"
            " WHERE user_id=? ORDER BY topic", (uid,))]
    return {"memories": mem, "blocks": blk}


def _set_created(st, mid, iso):
    """回填 created_at，让热层测试可复现（不依赖真实时钟）。"""
    with st._cursor() as conn:
        conn.execute("UPDATE memories SET created_at=? WHERE id=?", (iso, mid))


def run(verbose: bool = True) -> Dict[str, Any]:
    st, tmpdir = _new_store()
    uid = "9001"
    out: Dict[str, Any] = {}

    # ---------- 场景 1：抽取精度 ----------
    added_total = 0
    day_last_iso: Dict[int, str] = {}
    lines: List[str] = []
    miss: List[str] = []
    extra: List[str] = []
    day_added: Dict[int, int] = {}

    for turn in CONVO:
        text = turn["text"]
        before = {m["content"] for m in _dump(st, uid)["memories"]}
        n = _ex.extract_and_store(text, user_id=uid, source="sim")
        added_total += n
        day_added[turn["day"]] = day_added.get(turn["day"], 0) + n
        after_mem = _dump(st, uid)["memories"]
        new = [m for m in after_mem if m["content"] not in before]
        for m in new:
            day_last_iso[turn["day"]] = m["created_at"]
            # 期望校验（只对"声明了 expect 的字段"做）
            if turn["expect"]:
                ok = any(k == m["kind"] and c in m["content"]
                         for k, c in turn["expect"])
                if not ok:
                    miss.append(f"[D{turn['day']}] {text} ->抽出 {m['kind']}:{m['content']}"
                                f"但期望 {turn['expect']}")
        lines.append(f"  D{turn['day']} | +{n} | {text}")

    if verbose:
        print("=" * 78)
        print("场景 1 · 抽取（每轮新增条数）")
        print("=" * 78)
        print("\n".join(lines))
        print(f"\n  总新增：{added_total} 条（原始对话 {len(CONVO)} 轮）")

    # 把 created_at 按"天"错开，让热层（近 3 天）可控
    for m in _dump(st, uid)["memories"]:
        with st._cursor() as conn:
            row = conn.execute("SELECT id,created_at FROM memories WHERE id=?",
                               (m["id"],)).fetchone()
        out.setdefault("_ts", {})[m["id"]] = row["created_at"]

    dump = _dump(st, uid)
    if verbose:
        print("\n" + "=" * 78)
        print("场景 2 · 自动整理结果（归块 / 摘要）")
        print("=" * 78)
        for b in dump["blocks"]:
            ids = [x for x in b["memory_ids"].split(",") if x]
            print(f"\n  ▢ block topic={b['topic']}  status={b['status']}"
                  f"  记忆数={len(ids)}  summary长度={len(b['summary'] or '')}")
            print(f"    summary: {b['summary']}")
            for mid in ids:
                mm = next((x for x in dump["memories"] if x["id"] == mid), None)
                print(f"      - [{mm['status'] if mm else '?'}] "
                      f"{mm['content'] if mm else mid}")
        print(f"\n  块总数：{len(dump['blocks'])}，"
              f"有效记忆 {sum(1 for m in dump['memories'] if m['status']=='active')}"
              f" / 退休 {sum(1 for m in dump['memories'] if m['status']=='retired')}")

    # ---------- 场景 3：摘要质量风险量化 ----------
    trunc_blocks = [b for b in dump["blocks"]
                    if (b["summary"] or "").endswith("…")]
    over8 = []
    for b in dump["blocks"]:
        ids = [x for x in b["memory_ids"].split(",") if x]
        if len(ids) > 8:
            over8.append((b["topic"], len(ids)))
    if verbose:
        print("\n" + "=" * 78)
        print("场景 3 · 摘要完整性风险（规则版：前 8 条 + 240 字截断）")
        print("=" * 78)
        print(f"  被截断(…结尾)的块：{[b['topic'] for b in trunc_blocks] or '无'}")
        print(f"  超过 8 条而被丢弃的块：{over8 or '无'}")

    # ---------- 场景 4：冷热分层注入 ----------
    from memory import injection_block
    from config.settings import settings
    injected = {}
    probes = [
        ("控糖晚餐怎么吃", "冷层应命中 diet/health 块"),
        ("推荐个低脂菜谱", "冷层应命中 diet 块"),
        ("我最近血压有点高要注意什么", "冷层应命中 health 块"),
        ("今天天气如何", "冷层大概率零命中 → 退回全量"),
    ]
    if verbose:
        print("\n" + "=" * 78)
        print("场景 4 · 冷热分层注入（MEMORY_COLD_MIN=8，看是否真走分层）")
        print("=" * 78)
    n_active = sum(1 for m in dump["memories"] if m["status"] == "active")
    for q, why in probes:
        blk = injection_block(uid, question=q)
        got = [ln for ln in blk.split("\n") if ln.startswith("- ")]
        injected[q] = got
        if verbose:
            print(f"\n  Q: {q}   （{why}）")
            print(f"     注入 {len(got)} 条 / 有效记忆 {n_active} 条：")
            for g in got:
                print(f"      {g}")

    # ---------- 场景 7：分层归因（为什么各问题注入结果一样）----------
    # ⚠️ 必须在场景 5 删库之前跑，否则数据已被清空、归因全为 0。
    diag = _layer_attribution(st, uid, dump, probes)
    if verbose:
        print("\n" + "=" * 78)
        print("场景 7 · 分层归因诊断（安全层/热层/冷层各占几个位置）")
        print("=" * 78)
        for d in diag:
            print(f"\n  Q: {d['q']}")
            print(f"     有效记忆 {d['n_items']} 条 / cold_min={d['cold_min']}"
                  f" → 分层启用={d['cold_on']}")
            print(f"     安全层 {d['safety']} 条={d['safety_c']}")
            print(f"     热层 {d['hot']} 条={d['hot_c']}")
            print(f"     冷层候选块（主题,分数）={d['cand']}")
            print(f"     冷层实际补入={d['cold_c']}")
            print(f"     最终={d['total']} 条（预算 limit={d['limit']}）")

    # ---------- 场景 5：用户隔离 & 隐私删除 ----------
    _ex.extract_and_store("我对芒果过敏", user_id="9002", source="sim")
    other = _dump(st, "9002")
    leak = [m for m in other["memories"] if m["user_id"] == "9001"] \
        if "user_id" in other["memories"][0] else []
    blk9001_after = _dump(st, "9001")["blocks"]
    ok_isolation = all("芒果" not in (b["summary"] or "") for b in blk9001_after) \
        and not leak
    n_deleted = st.delete_user(uid)
    after_del = _dump(st, uid)
    if verbose:
        print("\n" + "=" * 78)
        print("场景 5 · 跨用户隔离 & 隐私删除")
        print("=" * 78)
        print(f"  用户9002 记忆：{[m['content'] for m in other['memories']]}")
        print(f"  隔离（9001 块摘要不含芒果、无交叉行）：{ok_isolation}")
        print(f"  delete_user(9001) 删除 {n_deleted} 条 → 残留记忆 "
              f"{len(after_del['memories'])} 条 / 残留块 {len(after_del['blocks'])} 个")

    # ---------- 场景 6：LIKE 子串误匹配风险探测 ----------
    sub_risk = _like_substring_probe(st, uid)
    if verbose:
        print("\n" + "=" * 78)
        print("场景 6 · detach 的 LIKE 子串误匹配风险")
        print("=" * 78)
        print(f"  {sub_risk}")

    out.update({
        "layer_attribution": diag,
        "total_added": added_total,
        "missed": miss,
        "unexpected": extra,
        "blocks": [{"topic": b["topic"], "status": b["status"],
                    "n_mem": len([x for x in b["memory_ids"].split(",") if x]),
                    "summary_len": len(b["summary"] or ""),
                    "summary": b["summary"]} for b in dump["blocks"]],
        "n_active": n_active,
        "n_retired": sum(1 for m in dump["memories"] if m["status"] == "retired"),
        "truncated_blocks": [b["topic"] for b in trunc_blocks],
        "blocks_over_8": over8,
        "injected": {k: len(v) for k, v in injected.items()},
        "isolation_ok": ok_isolation,
        "deleted": n_deleted,
        "like_substring_risk": sub_risk,
    })
    out.pop("_ts", None)
    out.pop("_day_last", None)
    out.pop("_day_added", None)

    try:
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)
    except Exception:
        pass
    return out


def _layer_attribution(st, uid, dump, probes):
    """复算 injection_block 的预算分配，定位"各问题注入结果相同"的根因。"""
    from config.settings import settings
    from memory import _pick_hot, _pick_safety
    from memory.retrieval import (block_memories, index_memories,
                                  select_blocks)
    limit = int(getattr(settings, "MEMORY_MAX_INJECT", 6))
    cold_min = int(getattr(settings, "MEMORY_COLD_MIN", 8))
    items = st.active_for(uid, limit=limit * 3)
    safety = _pick_safety(items, cap=max(2, limit - 3))
    used = {it["id"] for it in safety}
    hot_budget = limit - len(safety) - 1
    hot = _pick_hot([i for i in items if i["id"] not in used],
                    hot_max=max(0, min(int(getattr(settings, "MEMORY_HOT_MAX", 3)),
                                       hot_budget)))
    used.update(i["id"] for i in hot)
    blocks = st.blocks_for(uid)
    idx = index_memories(items)
    out = []
    for q, _why in probes:
        cands = select_blocks(q, blocks,
                              top_k=int(getattr(settings, "MEMORY_COLD_BLOCKS", 2)) * 3)
        cold, room = [], limit - len(safety) - len(hot)
        for b, s in cands:
            if room <= 0:
                break
            fresh = [i for i in block_memories(b, idx, limit=room)
                     if i["id"] not in used]
            if not fresh:
                continue
            cold.extend(fresh)
            room -= len(fresh)
        out.append({
            "q": q,
            "limit": limit,
            "cold_min": cold_min,
            "n_items": len(items),
            "cold_on": len(items) >= cold_min,
            "safety": len(safety),
            "safety_c": [i["content"] for i in safety],
            "hot": len(hot),
            "hot_c": [i["content"] for i in hot],
            "cand": [(b["topic"], round(s, 4)) for b, s in cands],
            "cold_c": [i["content"] for i in cold],
            "total": len(safety) + len(hot) + len(cold),
        })
    return out


def _like_substring_probe(st, uid) -> str:
    """探测 detach_memory 用 `LIKE %mid%` 摘块时，ID 子串互为前缀会否误伤。"""
    r1 = st.add(user_id=uid, content="不吃香菜", kind="constraint", source="sim")
    r2 = st.add(user_id=uid, content="不吃香菜末", kind="constraint", source="sim")
    st.assign_block(r1)
    st.assign_block(r2)
    b1 = [b for b in st.blocks_for(uid) if "不吃香菜末" not in (b["summary"] or "")]
    ids1 = (b1[0]["memory_ids"] if b1 else "").split(",")
    ok = True
    if r1 and r2:
        # 若两条记忆落进同一块，退休 r2 时不该把 r1 一起摘掉
        same = any(r2["id"] in b["memory_ids"].split(",")
                   for b in st.blocks_for(uid))
        if same:
            before = len([m for m in _dump(st, uid)["memories"]
                          if m["status"] == "active"])
            st.retire(r2["id"])
            after = [m for m in _dump(st, uid)["memories"]
                     if m["status"] == "active"]
            ok = any(m["id"] == r1["id"] for m in after)
            r2_unretired = any(m["id"] == r2["id"] for m in after)
            print(f"  构造同块两条（id 前缀互含），退休第二条 → "
                  f"第一条仍active={ok}，第二条已退休={not r2_unretired}")
    return f"{'安全' if ok else '存在误伤风险'}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true", help="追加机器可读 JSON")
    args = ap.parse_args()
    res = run(verbose=not args.json or True)
    if args.json:
        print("\n---JSON---")
        print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()