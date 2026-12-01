#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把整理后的知识库打包为 zip 放到桌面。
包含：来源目录、15 个修正后批次、评测集、schema、总览报告。
排除：向量库 chroma_db_storage、备份、脚本、日志。
"""
import json, os, zipfile, glob, datetime

KB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KNOW = os.path.join(KB, "knowledge")
REPORT = os.path.join(KB, "..", "test_results", "s10-kb-audit", "知识库总览与质量报告.md")
DESKTOP = "C:/Users/13425/Desktop"
DATE = datetime.datetime.now().strftime("%Y%m%d")
ZIP_PATH = os.path.join(DESKTOP, f"知识库-{DATE}.zip")

# 读取报告统计，写 README
stats = {"entries": "?", "batches": "?", "sources": "?"}
try:
    r = json.load(open(os.path.join(KB, "..", "test_results", "s10-kb-audit", "report.json"), encoding="utf-8"))
    stats["entries"] = r["summary"]["total_entries"]
    stats["batches"] = r["summary"]["batch_files"]
    stats["sources"] = r["summary"]["sources_known"]
except Exception:
    pass

readme = f"""# NutriPro 知识库（整理导出包）

导出时间：{datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}
条目总数：{stats['entries']} 条 ｜ 重建批次：{stats['batches']} 个 ｜ 已登记来源：{stats['sources']} 个

## 目录结构
- `sources/`            来源登记（中国官方 11 + 外部 7，见 external-v1.json）
- `review_batches/`     15 个重建批次，每条证据带页码溯源与 content_hash
- `eval/`               3 个独立评测集（来源评测 / 影子库基础 / 影子库改进）
- `schema-v2.json`      证据记录 schema（字段与必填约束）
- `知识库总览与质量报告.md`  本次整理的总览、分类统计与质量结论

## 重要说明
1. 全部 {stats['entries']} 条证据当前为 `pending_review`、尚未写入向量库（未入库）。
2. 跨来源共享文本（如坚果类等量交换表同文出现在两份官方指南）已保留，未做删除去重。
3. 本包为「来源知识」而非向量索引；向量库 chroma_db_storage 未包含在内（它可由上述 JSON 重新构建）。
4. 如需入库，需先完成人工/医学审核，再置 `approved` 并 ingest。
"""

def add_tree(zf, src_dir, arc_dir):
    cnt = 0
    for root, _, files in os.walk(src_dir):
        for fn in sorted(files):
            if not fn.endswith(".json"):
                continue
            p = os.path.join(root, fn)
            arc = os.path.join(arc_dir, os.path.relpath(p, src_dir))
            zf.write(p, arc)
            cnt += 1
    return cnt

with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
    zf.writestr("知识库/README.md", readme)
    if os.path.exists(REPORT):
        zf.write(REPORT, "知识库/知识库总览与质量报告.md")
    # sources
    n_src = add_tree(zf, os.path.join(KNOW, "sources"), "知识库/sources")
    # review_batches
    n_rb = add_tree(zf, os.path.join(KNOW, "review_batches"), "知识库/review_batches")
    # eval
    n_ev = add_tree(zf, os.path.join(KNOW, "eval"), "知识库/eval")
    # schema
    sch = os.path.join(KNOW, "schema-v2.json")
    if os.path.exists(sch):
        zf.write(sch, "知识库/schema-v2.json")

print(f"已生成: {ZIP_PATH}")
print(f"  来源目录文件: {n_src} ｜ 重建批次: {n_rb} ｜ 评测集: {n_ev} ｜ 报告+README+schema: 3")
sz = os.path.getsize(ZIP_PATH)
print(f"  压缩包大小: {sz/1024:.1f} KB")

# 校验可解压
with zipfile.ZipFile(ZIP_PATH) as z:
    bad = z.testzip()
    names = z.namelist()
print(f"  校验: {'OK' if bad is None else '损坏 ' + str(bad)} ｜ 条目数: {len(names)}")
print("  顶层:", sorted({n.split('/')[0] + '/' for n in names}))
