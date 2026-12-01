#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""知识库只读审计：扫描 ai_service/knowledge 下全部证据条目，输出清单与质量报告。
不修改任何文件。
"""
import json, glob, os, hashlib, collections, sys

KB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(KB, "..", "test_results", "s10-kb-audit")
os.makedirs(OUT, exist_ok=True)

def load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)

# ---- 来源目录（china-official + external 两份合并）----
sources = load(os.path.join(KB, "knowledge", "sources", "china-official-v1.json"))
src_by_id = {s["id"]: s for s in sources["sources"]}
ext_path = os.path.join(KB, "knowledge", "sources", "external-v1.json")
if os.path.exists(ext_path):
    ext = load(ext_path)
    for s in ext.get("sources", []):
        src_by_id.setdefault(s["id"], s)

# ---- 收集全部 review_batches 条目 ----
rows = []
batch_files = sorted(glob.glob(os.path.join(KB, "knowledge", "review_batches", "*.json")))
for bf in batch_files:
    d = load(bf)
    batch_name = os.path.basename(bf)
    for e in d.get("entries", []):
        sid = e.get("source_id", "")
        src = src_by_id.get(sid, {})
        loc = e.get("source_location") or {}
        rows.append({
            "batch": batch_name,
            "entry_id": e.get("id", ""),
            "kind": e.get("kind", ""),
            "title": e.get("title", ""),
            "review_status": e.get("review_status", ""),
            "version": e.get("version", None),
            "content_hash": e.get("content_hash", ""),
            "source_id": sid,
            "source_known": sid in src_by_id,
            "publisher_entry": e.get("publisher", ""),
            "edition_entry": e.get("edition", ""),
            "publisher_src": src.get("publisher", ""),
            "edition_src": src.get("edition", ""),
            "source_landing_url_entry": e.get("source_landing_url", ""),
            "source_landing_url_src": src.get("landing_url", ""),
            "document_class_entry": e.get("document_class", ""),
            "document_class_src": src.get("document_class", ""),
            "retrieval_domains_entry": e.get("retrieval_domains") or [],
            "retrieval_domains_src": src.get("retrieval_domains") or [],
            "population_tags_entry": e.get("population_tags") or [],
            "topic_tags_entry": e.get("topic_tags") or [],
            "source_url": e.get("source_url", ""),
            "source_file_sha256": e.get("source_file_sha256", ""),
            "source_location_state": loc.get("state", ""),
            "source_location_locs": loc.get("locations", []),
            "limitations": e.get("limitations", ""),
            "numeric_basis_present": "numeric_basis" in e,
        })

# ---- 聚合 ----
def counter(key):
    c = collections.Counter()
    for r in rows:
        c[r[key]] += 1
    return c

by_source = counter("source_id")
by_kind = counter("kind")
by_status = counter("review_status")
by_docclass = collections.Counter()
by_domain = collections.Counter()
for r in rows:
    if r["document_class_entry"]:
        by_docclass[r["document_class_entry"]] += 1
    for dom in r["retrieval_domains_entry"]:
        by_domain[dom] += 1

# ---- 重复检测（按 content_hash）----
# 区分两类：
#   intra_source_duplicate —— 同一 source_id 内出现相同文本，属真重复，可删
#   cross_source_shared     —— 不同 source_id 文本相同（如同一国家交换表被两份官方文件收录），保留不删
hash_groups = collections.defaultdict(list)
for r in rows:
    if r["content_hash"]:
        hash_groups[r["content_hash"]].append(r)

def classify(g):
    return "intra_source_duplicate" if len({x["source_id"] for x in g}) == 1 else "cross_source_shared"

dup_groups = {h: g for h, g in hash_groups.items() if len(g) > 1}
actionable_dups = {h: g for h, g in dup_groups.items() if classify(g) == "intra_source_duplicate"}
shared_dups = {h: g for h, g in dup_groups.items() if classify(g) == "cross_source_shared"}
actionable_extra = sum(len(g) - 1 for g in actionable_dups.values())  # 可删的真重复条数
shared_extra = sum(len(g) - 1 for g in shared_dups.values())

# ---- 缺失字段统计 ----
def missing(key_fn, label):
    n = sum(1 for r in rows if key_fn(r))
    return n

miss_pub = missing(lambda r: not r["publisher_entry"] and r["publisher_src"], "出版方(可从来源补全)")
miss_ed  = missing(lambda r: not r["edition_entry"] and r["edition_src"], "版本(可从来源补全)")
miss_land= missing(lambda r: not r["source_landing_url_entry"] and r["source_landing_url_src"], "来源落地页(可从来源补全)")
miss_dc  = missing(lambda r: not r["document_class_entry"] and r["document_class_src"], "文档类别(可从来源补全)")
miss_dom = missing(lambda r: not r["retrieval_domains_entry"] and r["retrieval_domains_src"], "检索域(可从来源补全)")
miss_pop = missing(lambda r: not r["population_tags_entry"], "人群标签(条目为空)")
miss_top = missing(lambda r: not r["topic_tags_entry"], "主题标签(条目为空)")
miss_ver = missing(lambda r: r["version"] is None, "版本号(缺失)")
miss_loc = missing(lambda r: not r["source_location_state"], "页码定位(缺失)")
miss_url = missing(lambda r: not r["source_url"] and not r["source_file_sha256"], "来源URL与sha均缺(不合规)")
orphans = [r for r in rows if not r["source_known"]]

# ---- schema 关键约束 ----
schema_issues = []
for r in rows:
    if not r["content_hash"] or not (isinstance(r["content_hash"], str) and len(r["content_hash"]) == 64):
        schema_issues.append((r["entry_id"], "content_hash 非 64 位 hex"))
    if r["kind"] == "nutrition_record" and not r["numeric_basis_present"]:
        schema_issues.append((r["entry_id"], "nutrition_record 缺 numeric_basis"))
    if r["review_status"] == "approved" and (not r.get("reviewed_by") or not r.get("reviewed_at")):
        schema_issues.append((r["entry_id"], "approved 缺 reviewed_by/at"))

# ---- 输出 ----
report = {
    "summary": {
        "total_entries": len(rows),
        "batch_files": len(batch_files),
        "sources_known": len(src_by_id),
        "by_kind": dict(by_kind),
        "by_status": dict(by_status),
        "by_docclass": dict(by_docclass),
        "by_domain": dict(by_domain),
        "by_source": dict(by_source),
    },
    "quality": {
        "duplicate_hash_groups": len(dup_groups),
        "actionable_duplicate_groups": len(actionable_dups),
        "actionable_duplicate_extra_entries": actionable_extra,
        "cross_source_shared_groups": len(shared_dups),
        "cross_source_shared_extra_entries": shared_extra,
        "missing_publisher_fillable": miss_pub,
        "missing_edition_fillable": miss_ed,
        "missing_landing_url_fillable": miss_land,
        "missing_docclass_fillable": miss_dc,
        "missing_domains_fillable": miss_dom,
        "missing_population_tags": miss_pop,
        "missing_topic_tags": miss_top,
        "missing_version": miss_ver,
        "missing_source_location": miss_loc,
        "noncompliant_url_and_sha": miss_url,
        "orphan_entries": len(orphans),
        "schema_issues": len(schema_issues),
    },
    "rows": rows,
    "dup_groups_detail": [
        {"hash": h[:12], "count": len(g),
         "batches": sorted({x["batch"] for x in g}),
         "sample_titles": [x["title"][:40] for x in g[:3]]}
        for h, g in sorted(dup_groups.items(), key=lambda kv: -len(kv[1]))
    ],
    "orphans_detail": [{"entry_id": o["entry_id"], "source_id": o["source_id"], "batch": o["batch"]} for o in orphans],
    "schema_issues_detail": [{"entry_id": e, "issue": i} for e, i in schema_issues],
}
with open(os.path.join(OUT, "report.json"), "w", encoding="utf-8") as f:
    json.dump(report, f, ensure_ascii=False, indent=2)

# ---- 控制台摘要 ----
print(f"批次文件: {len(batch_files)}  | 总条目: {len(rows)}  | 已知来源: {len(src_by_id)}")
print(f"kind: {dict(by_kind)}")
print(f"status: {dict(by_status)}")
print(f"docclass: {dict(by_docclass)}")
print(f"domain: {dict(by_domain)}")
print()
print("=== 质量指标 ===")
print(f"重复 hash 组: {len(dup_groups)} 组 | 真重复(同来源,可删): {len(actionable_dups)} 组/{actionable_extra} 条 | 跨来源共享(保留): {len(shared_dups)} 组/{shared_extra} 条")
print(f"出版方可补: {miss_pub}  版本可补: {miss_ed}  落地页可补: {miss_land}")
print(f"文档类别可补: {miss_dc}  检索域可补: {miss_dom}  人群标签空: {miss_pop}  主题标签空: {miss_top}")
print(f"版本号缺失: {miss_ver}  页码定位缺失: {miss_loc}  URL+sha均缺: {miss_url}  孤儿条目: {len(orphans)}  schema问题: {len(schema_issues)}")
print()
print("=== 按来源条目数 ===")
for sid, n in sorted(by_source.items(), key=lambda kv: -kv[1]):
    print(f"  {sid:<34} {n}")
print()
if dup_groups:
    print("=== 重复组（前 8） ===")
    for g in report["dup_groups_detail"][:8]:
        print(f"  [{g['count']}x] {g['hash']}  batches={g['batches']}  e.g. {g['sample_titles'][0]}")
print()
if orphans:
    print("=== 孤儿条目（source_id 不在来源目录） ===")
    for o in report["orphans_detail"][:10]:
        print(f"  {o['entry_id'][:50]}  src={o['source_id']}  batch={o['batch']}")
print()
if schema_issues:
    print("=== schema 问题（前 10） ===")
    for s in report["schema_issues_detail"][:10]:
        print(f"  {s['entry_id'][:40]}  {s['issue']}")
print(f"\n报告已写: {os.path.join(OUT, 'report.json')}")
