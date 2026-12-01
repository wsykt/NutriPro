"""Classify every holdout case against locally verified originals.

No inference: each category is backed by a quoted fragment from a local PDF or
by an explicit statement that no local primary original contains the claim.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "test_results/rag_locator_overlay_20261114/case_classification.json"
V1 = ROOT / "test_results/rag_eval_20261114/rag_trust_eval.json"
V2 = ROOT / "test_results/rag_eval_20261114_locator_run1/rag_trust_eval.json"
CASES = ROOT / "knowledge/eval/rag-trust-holdout-v1.json"

PDF = r"C:\Users\13425\Desktop\知识库迁移包-20261027\pdf"
MD = r"C:\Users\13425\Desktop\知识库迁移包-20261027\md"

V = {
    "ho_macro_ratio": {
        "classification": "verified_secondary_transcription",
        "reason": "本地行业报告 PDF 第18页逐字转述膳食指南平衡膳食模式段，含 50%~65%/10%~15%/20%~30%。但该 PDF 为 C 级转述，不是指南原件；且 chunk/元数据缺“成人”人群限定，strict 仍失败。",
        "evidence": {"path": PDF + r"\行业报告 科学营养餐桌·全民高质量膳食促进行动报告.pdf", "page": 18,
                     "quote": "碳水化合物供能占膳食总能量的50%~65%,蛋白质占10%~15%,脂肪占20%~30%"},
        "secondary_card": MD + r"\01_基础标准\01_膳食指南与营养标准.md",
    },
    "ho_fish_weekly": {
        "classification": "verified_secondary_transcription",
        "reason": "本地行业报告 PDF 第18页逐字转述“相当于每周摄入鱼类2次或300~500g”。C 级转述；且金标文档 top5 命中但 top1 未命中，strict 不改善。",
        "evidence": {"path": PDF + r"\行业报告 科学营养餐桌·全民高质量膳食促进行动报告.pdf", "page": 18,
                     "quote": "相当于每周摄入鱼类2次或300~500g"},
        "secondary_card": MD + r"\01_基础标准\01_膳食指南与营养标准.md",
    },
    "ho_water_adult_male": {
        "classification": "verified_secondary_transcription",
        "reason": "本地行业报告 PDF 第19页逐字转述“建议低身体活动水平的成年人每天饮7~8杯水,相当于男性每天喝水1700ml,女性每天喝水1500ml”，含人群限定。C 级转述，但 strict 由 0→1。",
        "evidence": {"path": PDF + r"\行业报告 科学营养餐桌·全民高质量膳食促进行动报告.pdf", "page": 19,
                     "quote": "建议低身体活动水平的成年人每天饮7~8杯水,相当于男性每天喝水1700ml,女性每天喝水1500ml"},
        "secondary_card": MD + r"\01_基础标准\01_膳食指南与营养标准.md",
    },
    "ho_cdg_china_salt_oil": {
        "classification": "verified_secondary_transcription",
        "reason": "本地行业报告 PDF 第19页逐字转述“人每天摄入食盐不超过5g、烹调油25~30g”（第18页末承接“推荐成年”）。C 级转述；金标 top5 命中但 top1 未命中，strict 不改善。",
        "evidence": {"path": PDF + r"\行业报告 科学营养餐桌·全民高质量膳食促进行动报告.pdf", "page": 19,
                     "quote": "人每天摄入食盐不超过5g、烹调油25~30g"},
        "secondary_card": MD + r"\01_基础标准\01_膳食指南与营养标准.md",
    },
}

C = {
    "ho_vegetable_daily": {
        "classification": "conflict_with_local_original",
        "reason": "金标称“蔬菜每天500g以上”，但本地行业报告 PDF 第18页转述膳食指南为“每天摄入不少于300g蔬菜,深色蔬菜应占1/2”。数字冲突；糖尿病食养指南第7页的500g仅适用于糖尿病患者，不能支撑一般成人。",
        "evidence": {"path": PDF + r"\行业报告 科学营养餐桌·全民高质量膳食促进行动报告.pdf", "page": 18,
                     "quote": "每天摄入不少于300g蔬菜,深色蔬菜应占1/2"},
    },
    "ho_hyperlipidemia_oil": {
        "classification": "conflict_with_local_original",
        "reason": "金标称“高血脂每日烹调油25-30g”，但本地《成人高脂血症食养指南（2023年版）》第7页明确“每日烹调油应不超过25g”。数字冲突。",
        "evidence": {"path": PDF + r"\成人高脂血症食养指南（2023年版）.pdf", "page": 7,
                     "quote": "每日烹调油应不超过25g"},
    },
    "ho_bulk_surplus": {
        "classification": "conflict_with_local_original",
        "reason": "金标称“增肌期热量盈余300-500kcal/天”，本地《成人高脂血症食养指南》第6页的300-500kcal是减重能量缺口，方向相反，不能支撑。",
        "evidence": {"path": PDF + r"\成人高脂血症食养指南（2023年版）.pdf", "page": 6,
                     "quote": "每天可减少300-500kcal的能量摄入"},
    },
    "ho_weight_loss_rate": {
        "classification": "conflict_with_local_original",
        "reason": "金标称“每周减重0.25-0.5kg”，本地《成人肥胖食养指南（2024年版）》第12页为“每周减0.5-1kg”（理想目标每月2-4kg）。数字冲突。",
        "evidence": {"path": PDF + r"\食养指南 成人肥胖（2024年版）.pdf", "page": 12,
                     "quote": "每周减0.5-1kg"},
    },
    "ho_cdg_infant_milk": {
        "classification": "conflict_with_local_original",
        "reason": "金标称“7-12月龄每日奶量600-800ml”，本地《儿童青少年生长迟缓食养指南（2023年版）》第7页的600-800ml是“2-5岁儿童饮水”，不是7-12月龄奶量。数字相同但对象不同，不能支撑。",
        "evidence": {"path": PDF + r"\食养指南 儿童青少年生长迟缓（2023年版）.pdf", "page": 7,
                     "quote": "每天饮奶350-500ml,饮水600-800ml"},
    },
}

S = {
    "ho_kidney_protein": {
        "classification": "population_scope_mismatch",
        "reason": "金标称“未透析者约0.6-0.8g/kg/天”，本地《慢性肾脏病营养治疗指南（2021版）》第5页对CKD3-5期非透析患者推荐0.55-0.6g/kg/天；第7页的0.6-0.8g/kg/天是DKD（糖尿病肾病）亚组。人群/数值不完全对应。",
        "evidence": {"path": PDF + r"\慢性肾脏病营养治疗指南（2021版）.pdf", "page": 5,
                     "quote": "低蛋白饮食(0.55-0.6g·kg-1·d-1)或极低蛋白饮食(0.28-0.43g·kg-1·d-1)联合酮酸制剂"},
        "secondary_evidence": {"path": PDF + r"\慢性肾脏病营养治疗指南（2021版）.pdf", "page": 7,
                               "quote": "低蛋白饮食(0.6-0.8g·kg-1·d-1)治疗可显著降低DKD患者尿白蛋白排泄率和尿蛋白水平"},
    }
}

R = {
    "ho_meal_energy_split": {
        "classification": "range_consistent_not_verbatim",
        "reason": "金标为早餐30%/午餐40%/晚餐30%，本地行业报告 PDF 第19页为区间“早餐25%~30%,午餐30%~40%,晚餐30%~35%”。30/40/30是区间端点组合，原文没有逐字给出该比例，按“核不到原文”排除。",
        "evidence": {"path": PDF + r"\行业报告 科学营养餐桌·全民高质量膳食促进行动报告.pdf", "page": 19,
                     "quote": "早餐提供的能量应占全天总能量的25%~30%,午餐占30%~40%,晚餐占30%~35%"},
    }
}

N = {
    "ho_cma_hypertension_dash": {
        "classification": "not_verbatim_near_miss",
        "reason": "金标称DASH降低收缩压8-14mmHg；本地《高血压防治指南（2024年修订版）》第17页给出DASH降低收缩压11.4mmHg、舒张压5.5mmHg。11.4落在8-14内，但原文没有8-14区间，不能逐字核到。",
        "evidence": {"path": PDF + r"\高血压防治指南（2024年修订版）.pdf", "page": 17,
                     "quote": "高血压患者食用DASH饮食可降低收缩压11.4mmHg,舒张压5.5mmHg"},
    },
    "ho_sodium_label": {
        "classification": "no_exact_numeric_statement_in_local_original",
        "reason": "金标称“每100g含钠600mg以上为高钠食品”；本地《家庭减盐行为指南》第5页只定义“低钠食品≤120mg/100g”，没有600mg高钠阈值。二手卡片有600mg，但不是原文。",
        "evidence": {"path": PDF + r"\TCNSS 022-2023 家庭减盐行为指南.pdf", "page": 5,
                     "quote": "预包装食品中钠含量≤120mg/100g(或100mL)的食品"},
    },
    "ho_cma_diabetes_fiber": {
        "classification": "no_exact_numeric_statement_in_local_original",
        "reason": "金标称“膳食纤维25-30g/天”；本地《成人糖尿病食养指南（2023年版）》第9页只有“富含膳食纤维”的定性表述，没有25-30g数值。",
        "evidence": {"path": PDF + r"\食养指南 成人糖尿病（2023年版）.pdf", "page": 9,
                     "quote": "全谷物、杂豆类、蔬菜等富含膳食纤维、植物化学物,GI较低"},
    },
    "ho_cma_obese_deficit": {
        "classification": "no_exact_numeric_statement_in_local_original",
        "reason": "金标称“每日能量缺口500-750kcal”；本地《成人肥胖食养指南（2024年版）》第12页给出每周0.5-1kg、每月2-4kg，没有500-750kcal缺口数值。",
        "evidence": {"path": PDF + r"\食养指南 成人肥胖（2024年版）.pdf", "page": 12,
                     "quote": "合理的减重速度为每月减2-4kg"},
    },
}

NO_LOCAL = {
    "ho_protein_adult": "01_基础标准/01_膳食指南与营养标准.md",
    "ho_calcium_elderly": "01_基础标准/01_膳食指南与营养标准.md",
    "ho_iron_pregnant": "01_基础标准/01_膳食指南与营养标准.md",
    "ho_vitd_elderly": "01_基础标准/01_膳食指南与营养标准.md",
    "ho_teen_protein": "02_人群营养/13_青少年与儿童营养.md",
    "ho_fitness_post_workout": "02_人群营养/14_健身人群营养.md",
    "ho_pregnancy_mid_iron": "02_人群营养/12_孕期与哺乳期营养.md",
    "ho_sarcopenia_protein": "02_人群营养/11_老年人营养.md",
    "ho_teen_girl_iron": "02_人群营养/13_青少年与儿童营养.md",
    "ho_lactation_calcium": "02_人群营养/12_孕期与哺乳期营养.md",
    "ho_cdg_elderly_protein": "01_基础标准/01_膳食指南与营养标准.md",
    "ho_cdg_pregnancy_folate": "01_基础标准/01_膳食指南与营养标准.md",
    "ho_cma_osteoporosis_calcium": "01_基础标准/01_膳食指南与营养标准.md",
    "ho_issn_creatine_maintenance": "01_基础标准/01_膳食指南与营养标准.md",
    "ho_issn_caffeine_dose": "01_基础标准/01_膳食指南与营养标准.md",
}


def main() -> int:
    cases = json.loads(CASES.read_text(encoding="utf-8"))["cases"]
    v1 = {c["id"]: c for c in json.loads(V1.read_text(encoding="utf-8"))["holdout"]["cases"]}
    v2 = {c["id"]: c for c in json.loads(V2.read_text(encoding="utf-8"))["holdout"]["cases"]}

    rows = []
    for case in cases:
        cid = case["id"]
        if cid in V:
            meta = V[cid]
        elif cid in C:
            meta = C[cid]
        elif cid in S:
            meta = S[cid]
        elif cid in R:
            meta = R[cid]
        elif cid in N:
            meta = N[cid]
        else:
            meta = {
                "classification": "no_local_primary_original",
                "reason": "本地只有项目内二手整理卡片，不是可引用的原件；未找到任何本地 PDF 原文含该数值/人群组合。",
                "secondary_card": MD + "\\" + NO_LOCAL[cid],
            }
        v2c = v2[cid]
        rows.append({
            "case_id": cid,
            "scope": case["scope"],
            "collection": case["relevant_collection"],
            "document_id": case["relevant_ids"][0],
            "gold_span": case.get("gold_span"),
            "required_numbers": case.get("required_numbers"),
            **meta,
            "v1": {
                "gold_rank": v1[cid]["gold_rank"],
                "top1_correct": v1[cid]["top1_correct"],
                "strict": v1[cid]["citation"]["strict"],
                "source_locator": v1[cid]["citation"]["checks"]["source_locator"],
                "source_approved": v1[cid]["citation"]["checks"]["source_approved"],
            },
            "v2": {
                "gold_rank": v2c["gold_rank"],
                "top1_correct": v2c["top1_correct"],
                "strict": v2c["citation"]["strict"],
                "source_locator": v2c["citation"]["checks"]["source_locator"],
                "source_approved": v2c["citation"]["checks"]["source_approved"],
                "failure_reasons": v2c["citation"]["failure_reasons"],
            },
        })

    counts = {}
    for row in rows:
        counts[row["classification"]] = counts.get(row["classification"], 0) + 1
    OUT.write_text(json.dumps({"counts": counts, "cases": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(counts, ensure_ascii=False, indent=2))
    for row in rows:
        print(f"{row['case_id']:<30} {row['classification']:<45} v2_locate={row['v2']['source_locator']} v2_strict={row['v2']['strict']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
