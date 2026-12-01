"""知识库内容扩充脚本（慢病人群专项 + 食物卡片 + 指南补全）。

背景
----
扩充前知识库（非模板）仅 30 条：kb_food 10 / kb_crowd 5 / kb_guide 15 /
kb_literature 0。其中 kb_crowd 只有通用人群（老年人/孕妇），
**糖尿病、高血压、高血脂、痛风、肾病五个慢病人群一条都没有** ——
而慢病饮食咨询正是本服务最高频的场景之一。

本脚本灌入三类内容（均为公认膳食原则，权威来源见各条 source）：
1. kb_crowd：5 个慢病人群膳食原则（每条含"请遵医嘱"边界）
2. kb_food：5 张食物营养卡片（蔬菜/肉蛋奶/豆类/饮料零食/食物互换份）
3. kb_guide：膳食指南 2022 核心推荐补全（推荐三~八，与已有的一二衔接）

用法：
    python scripts/fill_knowledge.py            # 灌入
    python scripts/fill_knowledge.py --dry-run  # 只打印不写入
"""

import os
import sys
import time
import uuid

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

# ----------------------------------------------------------------------
# 内容定义
# ----------------------------------------------------------------------

CROWD_ENTRIES = [
    {
        "id": "kb_crowd_diabetes",
        "target_crowd": "糖尿病",
        "doc": (
            "糖尿病膳食原则：主食定量、粗细搭配，优选低GI食物（燕麦、糙米、荞麦、"
            "红薯替代部分精米白面）；规律进餐；是否加餐及加餐时间应结合具体血糖波动和专业指导决定；"
            "蛋白质选鱼、禽、蛋、豆制品，限制肥肉与加工肉；蔬菜每日500g以上，"
            "水果在两餐之间适量吃（低GI优先：苹果、梨、柚子、草莓，每次约100g，"
            "监测血糖反应）；严格限制含糖饮料、甜食与酒精；烹调以蒸煮炖拌为主，少煎炸。"
            "血糖控制目标与饮食方案请遵医嘱，本内容仅为膳食科普参考。"
        ),
        "source": "中国居民膳食指南2022+糖尿病医学营养治疗共识",
    },
    {
        "id": "kb_crowd_hypertension",
        "target_crowd": "高血压",
        "doc": (
            "高血压膳食原则（DASH饮食模式）：严格限盐，每日食盐不超过5g，"
            "警惕酱油、蚝油、咸菜、腊肉等隐形盐；增钾——每日蔬菜500g以上，"
            "优选菠菜、芹菜、芥蓝、蘑菇、土豆、香蕉、橙子；补钙——每日奶制品300ml；"
            "蛋白质以鱼、禽胸肉、豆制品为主，减少肥肉与动物内脏；"
            "烹调油每日25-30g，多用蒸煮炖；戒酒或严格限酒；"
            "西柚（葡萄柚）与多种降压药、他汀有相互作用，服药期间避免。"
            "药物调整必须遵医嘱，食物不能替代药物治疗。"
        ),
        "source": "中国居民膳食指南2022+DASH饮食模式",
    },
    {
        "id": "kb_crowd_hyperlipidemia",
        "target_crowd": "高血脂",
        "doc": (
            "高血脂膳食原则：控制饱和脂肪——减少肥肉、动物油脂、奶油、棕榈油，"
            "每日烹调油25-30g；避免反式脂肪（人造奶油、起酥油点心、植脂末）；"
            "增加膳食纤维——每日蔬菜500g、全谷物和杂豆50-150g、燕麦可溶性纤维"
            "有助于降低LDL；蛋白质优选鱼类（尤其深海鱼每周2次）与豆制品；"
            "限制胆固醇摄入（动物内脏、蛋黄适量）；烹调以蒸煮拌替代油炸红烧；"
            "控制精制糖与酒精。降脂治疗方案请遵医嘱。"
        ),
        "source": "中国居民膳食指南2022+中国成人血脂管理指南",
    },
    {
        "id": "kb_crowd_gout",
        "target_crowd": "痛风",
        "doc": (
            "痛风膳食原则：限制高嘌呤食物——动物内脏、浓肉汤、火锅汤、沙丁鱼/凤尾鱼"
            "等小鱼干、酵母制品；中嘌呤食物（红肉、多数鱼类、豆制品）适量，"
            "急性发作期更严格控制；严格戒酒（尤其啤酒与白酒），酒精抑制尿酸排泄；"
            "限制果糖——含糖饮料、高果糖水果（荔枝、龙眼、榴莲）少食；"
            "每日饮水2000-3000ml促进尿酸排泄；低脂奶制品与适量鸡蛋是优质蛋白来源；"
            "肥胖者缓慢减重（快速减重反致尿酸升高）。急性期用药请遵医嘱。"
        ),
        "source": "中国高尿酸血症与痛风诊疗指南",
    },
    {
        "id": "kb_crowd_kidney",
        "target_crowd": "肾病",
        "doc": (
            "慢性肾病膳食原则（需按肾功能分期个体化，请遵医嘱）：蛋白质摄入需"
            "限量并重质量——未透析者约0.6-0.8g/kg/天，优选蛋、奶、瘦肉等优质蛋白；"
            "限磷——少选加工食品（含磷添加剂）、内脏、坚果、碳酸饮料；"
            "限钾——少选高钾食材（香蕉、橙子、土豆、蘑菇、低钠盐），"
            "蔬菜可焯水后烹调减少钾；低盐（每日<5g）；热量要充足以防蛋白质分解。"
            "本内容仅为科普，肾病饮食必须由医生或营养师按分期制定。"
        ),
        "source": "中国慢性肾脏病营养治疗临床实践指南",
    },
]

FOOD_ENTRIES = [
    {
        "id": "kb_food_vegetables",
        "doc": (
            "常见蔬菜营养卡片（每100g可食部）：菠菜 热量23kcal 钾311mg 膳食纤维2.2g；"
            "西兰花 36kcal 钾17mg（低钾适合肾病人群限量选择时注意）；油菜 23kcal；"
            "芹菜 22kcal 钾154mg 富含芹菜素与膳食纤维；胡萝卜 39kcal 富含β-胡萝卜素；"
            "番茄 20kcal 富含番茄红素；黄瓜 16kcal 水分高；土豆 81kcal 钾342mg（高钾）；"
            "香菇（鲜）26kcal。深色蔬菜应占每日蔬菜总量一半以上。"
        ),
        "source": "中国食物成分表2022",
    },
    {
        "id": "kb_food_protein",
        "doc": (
            "常见肉蛋奶营养卡片（每100g可食部）：鸡胸肉 133kcal 蛋白质19.4g 脂肪5g；"
            "猪瘦肉 143kcal 蛋白质20.3g；牛腱子 106kcal 蛋白质20.2g；"
            "鲈鱼 105kcal 蛋白质18.6g；虾 93kcal 蛋白质18.6g；"
            "鸡蛋（全） 139kcal 蛋白质13.3g（蛋黄含胆固醇约200mg）；"
            "牛奶 54kcal 蛋白质3.0g 钙104mg；无糖酸奶 72kcal 蛋白质3.2g；"
            "北豆腐 116kcal 蛋白质12.2g；鸡腿肉（去皮）约120kcal。"
        ),
        "source": "中国食物成分表2022",
    },
    {
        "id": "kb_food_cereals_beans",
        "doc": (
            "常见主食与豆类营养卡片（每100g）：大米（生）346kcal GI高（白米饭GI73）；"
            "燕麦片 377kcal GI42（低GI优选，β-葡聚糖丰富）；糙米 348kcal GI56；"
            "荞麦面 GI54；红薯（生）90kcal GI77；全麦面包 GI50；"
            "红豆（干）324kcal 蛋白质20.2g（中嘌呤，痛风急性期限量）；"
            "黄豆 390kcal 蛋白质35g；绿豆 329kcal GI27.2。全谷物杂豆应占主食1/3。"
        ),
        "source": "中国食物成分表2022+食物血糖生成指数表",
    },
    {
        "id": "kb_food_drinks_snacks",
        "doc": (
            "含糖饮料与零食警示卡片：可乐（330ml）约含糖35g（接近每日添加糖上限50g的"
            "70%）；果汁饮料含糖量普遍8-12%；奶茶（中杯全糖）含糖量可达40-60g；"
            "饼干、蛋糕、蜜饯属高糖高油加工食品。添加糖建议每日不超过50g、"
            "最好控制在25g以下；最佳饮品是白开水，每日1500-1700ml。"
            "痛风、糖尿病、减重人群应严格限制含糖饮料。"
        ),
        "source": "中国居民膳食指南2022",
    },
    {
        "id": "kb_food_exchange",
        "doc": (
            "食物互换份工具（每份约90kcal）：谷薯类——25g大米/生面条或100g红薯；"
            "肉蛋类——50g瘦肉或1个鸡蛋或25g黄豆；蔬果类——500g蔬菜或200g水果；"
            "奶类——160ml牛奶；油脂类——10g烹调油。同类食物按份互换可在控制"
            "总热量的同时保证食物多样，例如午餐米饭换成等份红薯、"
            "猪肉换成等量鱼肉。"
        ),
        "source": "中国居民膳食指南2022食物交换份法",
    },
]

GUIDE_ENTRIES = [
    {
        "id": "kb_guide_2022_rec3",
        "doc": (
            "中国居民膳食指南2022核心推荐三：常吃适量的鱼、禽、蛋和瘦肉。"
            "每周最好吃鱼2次或300-500g，蛋类300-350g，畜禽肉300-500g；"
            "优先选择水产与禽肉（白肉），少吃深加工肉制品（香肠、腊肉、罐头）；"
            "鸡蛋营养丰富，健康人群每天1个鸡蛋（蛋黄不弃）。"
        ),
    },
    {
        "id": "kb_guide_2022_rec4",
        "doc": (
            "中国居民膳食指南2022核心推荐四：多吃蔬果、奶类、全谷和大豆。"
            "蔬菜每天500g以上（深色蔬菜占一半）；水果每天200-350g（不能用果汁替代）；"
            "奶及奶制品每天300-500g；全谷物和杂豆每天50-150g；"
            "大豆及坚果每天25-35g。"
        ),
    },
    {
        "id": "kb_guide_2022_rec5",
        "doc": (
            "中国居民膳食指南2022核心推荐五：适量饮水，少量多次。"
            "低身体活动水平成年男性每天喝水1700ml，女性1500ml；"
            "主动饮水而非渴了才喝，推荐白开水与淡茶水，少喝含糖饮料；"
            "运动或大量出汗后需适量增加补水。"
        ),
    },
    {
        "id": "kb_guide_2022_rec6",
        "doc": (
            "中国居民膳食指南2022核心推荐六：规律进餐，足量饮水，会烹会选，"
            "会看标签。合理分配一日三餐（早餐30%、午餐40%、晚餐30%）；"
            "不暴饮暴食、不偏食节食；选购食品看营养成分表与配料表，"
            "关注钠、添加糖、饱和脂肪含量。"
        ),
    },
    {
        "id": "kb_guide_2022_rec7",
        "doc": (
            "中国居民膳食指南2022核心推荐七：公筷分餐，杜绝浪费。"
            "多人聚餐使用公筷公勺、推行分餐制，减少幽门螺杆菌等经口传播疾病风险；"
            "按需备餐、小份多样，珍惜食物不浪费。"
        ),
    },
]


def build_records():
    """构造 (collection, id, document, metadata) 列表。"""
    records = []
    for e in CROWD_ENTRIES:
        records.append((
            "kb_crowd", e["id"], e["doc"],
            {"target_crowd": e["target_crowd"], "source": e["source"],
             "category": "crowd_specific",
             "ingest_time": time.strftime("%Y-%m-%d %H:%M:%S")},
        ))
    for e in FOOD_ENTRIES:
        records.append((
            "kb_food", e["id"], e["doc"],
            {"category": "food_knowledge", "source": e["source"],
             "ingest_time": time.strftime("%Y-%m-%d %H:%M:%S")},
        ))
    for e in GUIDE_ENTRIES:
        records.append((
            "kb_guide", e["id"], e["doc"],
            {"category": "dietary_guideline", "source": "中国居民膳食指南2022",
             "ingest_time": time.strftime("%Y-%m-%d %H:%M:%S")},
        ))
    return records


def main():
    dry_run = "--dry-run" in sys.argv
    records = build_records()

    if dry_run:
        for col, cid, doc, meta in records:
            print(f"[DRY] {col:10s} {cid:26s} {len(doc)}字 | {doc[:50]}")
        print(f"\n共 {len(records)} 条（未写入）")
        return

    from vector.retriever import retriever

    # 幂等：跳过已存在的 id
    existing = set()
    for col_name in ("kb_crowd", "kb_food", "kb_guide"):
        existing |= set(retriever.collections[col_name].get(include=[])["ids"] or [])

    fresh = [r for r in records if r[1] not in existing]
    if not fresh:
        print("所有条目已存在，无需写入")
        return

    # 按集合分组 upsert
    by_col = {}
    for col, cid, doc, meta in fresh:
        by_col.setdefault(col, []).append((cid, doc, meta))

    for col, items in by_col.items():
        retriever.collections[col].upsert(
            ids=[i[0] for i in items],
            documents=[i[1] for i in items],
            metadatas=[i[2] for i in items],
        )
        print(f"[{col}] 写入 {len(items)} 条")

    # 重建 BM25（新内容要能走关键词通道）
    retriever._build_bm25_index()
    print("\n各集合现状：")
    for name in ("kb_food", "kb_crowd", "kb_guide", "kb_literature"):
        print(f"  {name:14s} {retriever.collections[name].count()} 条")


if __name__ == "__main__":
    main()
