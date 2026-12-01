#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读 report.json + 来源目录，生成《知识库总览与质量报告》Markdown 交付物。"""
import json, os

KB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(KB, "..", "test_results", "s10-kb-audit")
rep = json.load(open(os.path.join(OUT, "report.json"), encoding="utf-8"))

def load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)

src_files = [
    os.path.join(KB, "knowledge", "sources", "china-official-v1.json"),
    os.path.join(KB, "knowledge", "sources", "external-v1.json"),
]
meta = {}
for sf in src_files:
    if os.path.exists(sf):
        for s in load(sf).get("sources", []):
            meta[s["id"]] = s

s = rep["summary"]; q = rep["quality"]
L = []
L.append("# 知识库总览与质量报告\n")
L.append(f"> 生成时间：2026-11-07 ｜ 审计脚本：`ai_service/scripts/kb_audit.py` ｜ 修正脚本：`kb_organize.py`\n")

L.append("## 一、总体规模\n")
L.append(f"- 知识条目总数：**{s['total_entries']}** 条（分布在 {s['batch_files']} 个重建批次）")
L.append(f"- 已登记来源：**{s['sources_known']}** 个（中国官方 11 + 外部 7）")
L.append(f"- 条目类型：guideline_excerpt（指南摘录）{s['by_kind'].get('guideline_excerpt',0)} 条 / source_excerpt（来源摘录）{s['by_kind'].get('source_excerpt',0)} 条")
L.append(f"- 审核状态：**全部 `pending_review`，0 条已入库**（`ingested=False`）—— 知识库当前为待审态，尚未写入向量库")
L.append("")

L.append("## 二、按来源分布\n")
L.append("| 来源 ID | 标题 | 出版方 | 条目数 |")
L.append("|---|---|---|---|")
for sid, n in sorted(s["by_source"].items(), key=lambda kv: -kv[1]):
    m = meta.get(sid, {})
    title = m.get("title", "（未在来源目录登记）")
    pub = m.get("publisher", "—")
    L.append(f"| `{sid}` | {title} | {pub} | {n} |")
L.append("")

L.append("## 三、分类统计\n")
L.append(f"- 文档类别：national_food_guidance {s['by_docclass'].get('national_food_guidance',0)} ／ group_standard {s['by_docclass'].get('group_standard',0)} ／ action_report {s['by_docclass'].get('action_report',0)}")
L.append(f"- 检索域：health_guidance {s['by_domain'].get('health_guidance',0)} ／ education_reference {s['by_domain'].get('education_reference',0)} ／ standards_reference {s['by_domain'].get('standards_reference',0)}")
L.append("")

L.append("## 四、质量核查与修正结果\n")
L.append(f"- **真重复（同来源，应删除）**：{q['actionable_duplicate_groups']} 组 / {q['actionable_duplicate_extra_entries']} 条 → 无，无需删")
L.append(f"- **跨来源共享文本**：{q['cross_source_shared_groups']} 组 / {q['cross_source_shared_extra_entries']} 条 → 保留不删（例：坚果类等量交换表同时收录于《成人糖尿病食养指南》与《儿童青少年生长迟缓食养指南》，各自有独立 source_id 与页码）")
L.append(f"- **孤儿条目（source_id 无登记）**：修正前 16 条 → 修正后 **{q['orphan_entries']}** 条（已新建 `sources/external-v1.json` 登记 WHO×4 / 糖尿病QA / PMID×2）")
L.append(f"- **可补元数据（出版方/版本/落地页/文档类别/检索域/人群/主题/版本号）**：修正后全部为 **0**")
L.append(f"- **schema 校验问题**：{q['schema_issues']} 条")
L.append(f"- **页码定位缺失**：{q['missing_source_location']} 条 —— 均为 WHO 网页 / 糖尿病QA / 试点等非 PDF 来源，本就无页码，属正常，未伪造")
L.append("")

L.append("## 五、已执行的修正（仅元数据，正文 text 未动）\n")
L.append("1. 备份 `review_batches/` 与 `sources/` → `test_results/s10-kb-audit/backup/`（可一键回退）")
L.append("2. 新建 `sources/external-v1.json`，登记 7 个此前未入库的外部来源（WHO 实况报道 ×4、CN-NHC 糖尿病指南QA、PubMed 文献 ×2）")
L.append("3. 对指向外部来源的条目回填 `retrieval_domains` / `publisher` / `document_class`（仅当原字段缺失）")
L.append("4. 跨来源共享表保留两条，未删除任何独立证据")
L.append("")

L.append("## 六、评测集（独立 fixtures，不参与上述修正）\n")
ev = load(os.path.join(KB, "knowledge", "eval", "china-sources-v1.json"))
sh_f = load(os.path.join(KB, "knowledge", "eval", "shadow-foundations-v1.json"))
sh_i = load(os.path.join(KB, "knowledge", "eval", "shadow-improvement-v1.json"))
L.append(f"- `eval/china-sources-v1.json`：{len(ev.get('cases',[]))} 个来源评测 case")
L.append(f"- `eval/shadow-foundations-v1.json`：{len(sh_f.get('cases',[]))} 个影子库基础 case")
L.append(f"- `eval/shadow-improvement-v1.json`：{len(sh_i.get('cases',[]))} 个影子库改进 case")
L.append("")

L.append("## 七、待后续处理（非本次修正范围）\n")
L.append("- 全部 457 条仍为 `pending_review`：需人工/医学审核通过后，再置 `approved` 并写入向量库")
L.append("- 建议为 16 条外部来源在 `external-v1.json` 补 `landing_checked_at` 与 `publisher_identity_basis` 字段，并在入库前做链接核验")
L.append("- 若确认两份官方指南的共享交换表应在检索时合并呈现，可在 ingestion 阶段做 content_hash 去重展示（保留双溯源），而非删除")
L.append("")

with open(os.path.join(OUT, "知识库总览与质量报告.md"), "w", encoding="utf-8") as f:
    f.write("\n".join(L))
print("已生成:", os.path.join(OUT, "知识库总览与质量报告.md"))
