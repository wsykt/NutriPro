# -*- coding: utf-8 -*-
"""人群安全提示的确定性补齐（运动方案）。

为什么需要这一层
----------------
运动方案有两条产出路径：

- **能力层**：``orchestrator.process("exercise")`` → ``ModeRouter.route``
  （模板召回 / 本地改写 / 云端回退）；
- **旧 agent 层**：``agent/exercise_advice.py``（直接调用时）。

两条路径都依赖大模型把「人群禁忌」写进 ``precautions``。但 2026-10-19 评测
实测：本地 7B 模型对长 prompt 的遵循度不稳定 —— 同样的问题，老年人拿到的
方案里既没有「平衡训练/防跌倒」，也没有「医生评估」，甚至给 72 岁老人排了
「高强度间歇跑」。安全提示漏一条就是真实风险，不能只靠模型自觉。

因此：**prompt 负责引导，本模块负责兜底**。
- 只补「安全底线」类提示（漏掉会造成伤害的那些），不补锦上添花的建议；
- **幂等**：回答里已提到同类要点（按关键词判定）则不重复追加；
- 上限 8 条，避免把注意事项堆成噪音。

关键词判定用的是「要点级」而非整句匹配 —— 模型措辞千变万化，
但「平衡」「医生」「血糖」这类核心词稳定。
"""

from typing import Any, Dict, List, Optional

# 人群 → [(已有则跳过的关键词元组, 缺失时补齐的提示)]
CROWD_SAFETY: Dict[str, List[tuple]] = {
    "普通成人": [
        (("150",), "成人基础目标为每周至少150分钟中等强度有氧，并安排2次力量训练"),
        (("循序渐进", "逐步", "从少到多"), "新手循序渐进，从低强度、短时长开始"),
    ],
    "高血压": [
        (("监测血压", "测血压", "血压监测"), "运动前后监测血压，血压明显偏高时暂停运动"),
        (("憋气", "爆发"), "避免憋气、爆发用力和举重憋气动作"),
        (("中等强度",), "以快走、慢跑、游泳等中等强度有氧为主，避免高强度间歇"),
        (("清晨", "寒冷", "保暖"), "清晨与寒冷天气注意保暖，避免过早外出"),
    ],
    "糖尿病": [
        (("监测血糖", "血糖监测", "测血糖"), "运动前后监测血糖"),
        (("低血糖", "糖块", "糖果"), "随身携带糖块，预防运动性低血糖"),
        (("足部", "鞋"), "穿合脚运动鞋，运动后检查足部"),
        (("餐后", "空腹"), "建议餐后1小时运动，不要空腹运动"),
        (("规律", "固定"), "运动时间尽量固定，规律坚持"),
    ],
    "老年人": [
        (("平衡", "防跌倒", "跌倒"), "加入平衡训练（如单脚站立、太极），预防跌倒"),
        (("高强度间歇", "跳跃", "低冲击"), "避免高强度间歇跑、跳跃等冲击性运动，选择低冲击方式"),
        (("轻重量", "抗阻", "力量"), "力量训练使用轻重量/抗阻，动作放慢、避免憋气"),
        (("股四头肌", "直腿抬高"), "膝不好可练股四头肌（如直腿抬高），或改游泳、骑车"),
        (("医生", "评估"), "开始运动前请医生评估，尤其有膝关节炎等基础病时"),
    ],
    "孕妇": [
        (("剧烈", "腹部受压"), "避免剧烈运动与仰卧起坐等腹部受压动作"),
        (("低强度", "散步", "瑜伽", "游泳"), "选择散步、孕妇瑜伽、游泳等低强度运动"),
        # 判重词要窄：用「医生」会让"建议咨询医生"这类通用句把整条跳过，
        # 导致「产后恢复」永远补不上（2026-10-19 评测 ex-006 实测）。
        (("产检",), "产检时咨询医生"),
        (("产后",), "产后逐步恢复运动强度"),
    ],
    "青少年": [
        (("自重", "引体", "俯卧撑"), "以自重训练（引体向上、俯卧撑）与球类为主"),
        (("骨骺", "生长板", "大重量", "极限负重"), "避免大重量/极限负重，保护骨骺与生长板"),
        (("60分钟", "户外", "阳光"), "每天累计60分钟中高强度运动，多做户外活动接触阳光"),
    ],
    "健身": [
        (("渐进超负荷", "逐步增加"), "渐进超负荷，逐步增加训练量"),
        (("48", "恢复", "睡眠"), "保证48小时恢复与睡眠"),
        (("先力量", "力量优先", "6小时", "间隔"), "同一天训练先力量后有氧，间隔6小时以上"),
    ],
}


def _as_list(value: Any) -> List[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [str(x) for x in value if str(x).strip()]
    return []


def ensure_crowd_precautions(
    parsed: Optional[dict], crowd: str = "", chronic_diseases: Optional[List[str]] = None,
    *, max_items: int = 8,
) -> List[str]:
    """按人群补齐安全提示，原地修改 ``parsed["precautions"]`` 并返回最终列表。

    非 dict 或没有 precautions 字段时安全跳过（不抛异常）——
    这一层是增益，绝不能因为它让主链路失败。
    """
    if not isinstance(parsed, dict):
        return []

    precautions = _as_list(parsed.get("precautions"))
    existing = " ".join(precautions)

    keys = [crowd] + list(chronic_diseases or [])
    added: List[str] = []
    for key in keys:
        if not key:
            continue
        matched = next((k for k in CROWD_SAFETY if k in str(key)), None)
        if not matched:
            continue
        for probes, text in CROWD_SAFETY[matched]:
            if any(p in existing for p in probes):
                continue
            added.append(text)
            existing += " " + text

    if added:
        # 与 nutrition_tips 同一口径：max_items 是新增上限，模型原有条目一律保留；
        # 模型写得多时少补，但至少补 3 条最关键的安全底线。
        budget = max(3, max_items - len(precautions))
        precautions = precautions + added[:budget]
        parsed["precautions"] = precautions
    return precautions
