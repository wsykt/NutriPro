#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""知识库质量修正（仅元数据，不动正文 text / 不删真正独立的证据条目）。
步骤：
  1) 备份 review_batches 与 sources 到 test_results/s10-kb-audit/backup/
  2) 新建 sources/external-v1.json 登记未入库的外部来源（WHO/PMID/糖尿病QA）
  3) 对指向外部来源的条目回填 retrieval_domains / publisher（仅当缺失）
  4) 跨来源共享表（同一文本出现在两份官方文件）保留不删，仅记录
修正后调用 kb_audit 逻辑复检。
"""
import json, glob, os, shutil, datetime

KB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REV = os.path.join(KB, "knowledge", "review_batches")
SRC = os.path.join(KB, "knowledge", "sources")
BAK = os.path.join(KB, "..", "test_results", "s10-kb-audit", "backup")
os.makedirs(BAK, exist_ok=True)

def load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)
def dump(p, o):
    with open(p, "w", encoding="utf-8") as f:
        json.dump(o, f, ensure_ascii=False, indent=2)

# ---- 1) 备份 ----
ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
b_rev = os.path.join(BAK, f"review_batches-{ts}")
b_src = os.path.join(BAK, f"sources-{ts}")
if not os.path.exists(b_rev):
    shutil.copytree(REV, b_rev)
if not os.path.exists(b_src):
    shutil.copytree(SRC, b_src)
print(f"备份完成: {b_rev}\n           {b_src}")

# ---- 2) 外部来源登记 ----
external = [
    {"id": "WHO:healthy-diet", "title": "健康饮食（WHO 实况报道）",
     "publisher": "世界卫生组织（WHO）", "document_class": None,
     "retrieval_domains": ["health_guidance", "education_reference"],
     "source_url": "https://www.who.int/news-room/fact-sheets/detail/healthy-diet",
     "population_tags": ["10岁以上"], "scope": "WHO 全球膳食与风险因素科普，不替代各国临床指南。"},
    {"id": "WHO:physical-activity", "title": "身体活动（WHO 实况报道）",
     "publisher": "世界卫生组织（WHO）", "document_class": None,
     "retrieval_domains": ["health_guidance"],
     "source_url": "https://www.who.int/news-room/fact-sheets/detail/physical-activity",
     "population_tags": ["通用"], "scope": "WHO 身体活动量与健康关系科普。"},
    {"id": "WHO:obesity-and-overweight", "title": "肥胖与超重（WHO 实况报道）",
     "publisher": "世界卫生组织（WHO）", "document_class": None,
     "retrieval_domains": ["health_guidance"],
     "source_url": "https://www.who.int/news-room/fact-sheets/detail/obesity-and-overweight",
     "population_tags": ["通用", "儿童"], "scope": "WHO 成人/儿童超重肥胖界定科普，儿童须用生长参照。"},
    {"id": "WHO:noncommunicable-diseases", "title": "非传染性疾病（WHO 实况报道）",
     "publisher": "世界卫生组织（WHO）", "document_class": None,
     "retrieval_domains": ["health_guidance"],
     "source_url": "https://www.who.int/news-room/fact-sheets/detail/noncommunicable-diseases",
     "population_tags": ["通用"], "scope": "WHO 非传染性疾病风险科普。"},
    {"id": "CN-NHC:diabetes-2023-QA", "title": "成人糖尿病食养指南（2023年版）·适用范围与问答说明",
     "publisher": "国家卫生健康委办公厅", "document_class": "national_food_guidance",
     "retrieval_domains": ["health_guidance"],
     "source_url": "https://cdcp.gd.gov.cn/attachment/0/519/519696/4177304.pdf",
     "population_tags": ["成人2型糖尿病患者"], "scope": "糖尿病食养指南的适用范围与加餐等问答说明，不替代药物治疗。"},
    {"id": "PMID:29466592", "title": "DIETFITS 随机试验（JAMA 2018）",
     "publisher": "JAMA", "document_class": None,
     "retrieval_domains": ["health_guidance"],
     "source_url": "https://pubmed.ncbi.nlm.nih.gov/29466592/",
     "population_tags": ["18—50岁无糖尿病超重或肥胖成人"], "scope": "低脂 vs 低碳水饮食随机试验，结论有严格适用边界。"},
    {"id": "PMID:34459569", "title": "SSaSS 代盐随机试验（NEJM 2021）",
     "publisher": "New England Journal of Medicine", "document_class": None,
     "retrieval_domains": ["health_guidance"],
     "source_url": "https://pubmed.ncbi.nlm.nih.gov/34459569/",
     "population_tags": ["既往卒中或60岁及以上且高血压的中国农村人群"], "scope": "代盐干预卒中/心血管结局随机试验，结论有严格适用边界。"},
]
ext_path = os.path.join(SRC, "external-v1.json")
if not os.path.exists(ext_path):
    dump(ext_path, {"version": 1, "purpose": "登记 china-official-v1.json 未覆盖的外部来源（WHO 实况报道 / PubMed 文献 / 糖尿病指南QA），使证据条目溯源完整。", "sources": external})
    print(f"新建外部来源目录: {ext_path}（{len(external)} 个来源）")
else:
    print("external-v1.json 已存在，跳过新建")

# ---- 3) 回填条目缺失的元数据（仅当缺失）----
ext_by_id = {s["id"]: s for s in external}
patched_batches = 0
patched_fields = 0
for bf in sorted(glob.glob(os.path.join(REV, "*.json"))):
    d = load(bf)
    changed = False
    for e in d.get("entries", []):
        reg = ext_by_id.get(e.get("source_id", ""))
        if not reg:
            continue
        if not e.get("retrieval_domains"):
            e["retrieval_domains"] = list(reg.get("retrieval_domains", []))
            changed = True; patched_fields += 1
        if not e.get("publisher") and reg.get("publisher"):
            e["publisher"] = reg["publisher"]
            changed = True; patched_fields += 1
        # document_class 仅在来源提供且条目缺失时回填（须落在 schema 枚举内）
        if not e.get("document_class") and reg.get("document_class"):
            e["document_class"] = reg["document_class"]
            changed = True; patched_fields += 1
    if changed:
        dump(bf, d)
        patched_batches += 1
print(f"回填条目: {patched_batches} 个批次, {patched_fields} 个字段（retrieval_domains / publisher）")
print("说明: 跨来源共享表（坚果类等量交换表）文本相同但分属两份官方文件，保留两条，不删。")
