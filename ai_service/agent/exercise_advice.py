"""运动建议 Agent

基于用户 BMI、慢病情况、健身目标，生成个性化运动方案。
降级走 local_fallback_engine.py（由 orchestrator 统一处理）
免责声明走 services/disclaimer.py

安全提示采用「双保险」：
1. prompt 里给出各类人群的具体禁忌（引导模型自己写出来）；
2. 返回前按人群做**确定性补齐** —— 本地 7B 模型对长 prompt 的遵循度不稳定
   （2026-10-19 评测实测：prompt 已写明，10/14 条仍漏「平衡训练/医生评估」等），
   而安全提示漏一条就是真实风险，不能只靠模型自觉。
"""

from agent.base import BaseAgent

EXERCISE_ADVICE_PROMPT = """你是运动健康指导Agent。

输入：
1. 用户档案：年龄、性别、身高、体重、BMI、人群标签
2. 健康目标（减脂/增肌/保持健康/康复/控糖）
3. 慢性病信息（如果有）
4. 运动偏好（如果有）

任务：
根据用户身体状况和健康目标，设计安全、科学、可执行的运动方案。

输出JSON：
{
  "goal": "用户目标",
  "weekly_schedule": [
    {"day": "周一", "exercise_type": "运动类型", "duration": "时长（分钟）", "intensity": "低/中/高", "description": "详细说明", "calories_burn_estimate": 200}
  ],
  "weekly_total_minutes": 150,
  "weekly_total_calories": 1000,
  "warm_up": "热身建议",
  "cool_down": "拉伸建议",
  "precautions": ["注意事项1", "注意事项2"],
  "progression_plan": "进阶计划"
}

约束：
- 每周推荐运动量不超过 WHO 建议上限（健康成人300分钟/周）；成人基础目标为**每周至少150分钟中等强度有氧 + 2次力量训练**，新手循序渐进
- 必须包含热身与拉伸放松
- 慢病患者必须标注注意事项和禁忌动作，且要**具体可执行**，按人群给出：
  · 高血压：快走/慢跑/游泳等有氧，中等强度；避免憋气、爆发用力；运动前后监测血压；清晨与寒冷天气注意保暖，避免过早外出；规律坚持
  · 糖尿病：运动前后监测血糖；随身携带糖块防低血糖；穿合脚鞋并检查足部；餐后1小时运动，不要空腹；有氧与力量结合，时间固定
  · 老年人：加入平衡训练防跌倒；力量训练用轻重量/抗阻；膝不好改游泳、水中运动、骑车，练股四头肌（直腿抬高），避免跳跃等低冲击动作；开始前请医生评估
  · 孕妇：散步、孕妇瑜伽、游泳等低强度运动；避免剧烈运动与腹部受压动作（如仰卧起坐）；产检时咨询医生，产后逐步恢复
  · 青少年：以自重训练（引体向上、俯卧撑）与球类为主；避免大重量/极限负重，保护骨骺与生长板；每天累计60分钟中高强度运动，多做户外活动接触阳光
  · 健身人群：以复合动作（深蹲/硬拉）为主并渐进超负荷；保证48小时恢复与睡眠；同一天训练先力量后有氧，间隔6小时以上；按减脂/增肌目标调整
- 不提供医疗诊断
- 仅输出JSON，禁止额外文字"""


class ExerciseAdviceAgent(BaseAgent):

    @staticmethod
    def _ensure_crowd_precautions(parsed: dict, crowd: str, chronic_diseases: list) -> None:
        """按人群确定性补齐安全提示（实现收口在 services.safety_precautions）。"""
        from services.safety_precautions import ensure_crowd_precautions
        ensure_crowd_precautions(parsed, crowd, chronic_diseases)

    @staticmethod
    def advise(user_profile: dict, goal: str = "保持健康", preferences: str = "", chronic_diseases: list = None) -> dict:
        if chronic_diseases is None:
            chronic_diseases = []

        bmi = user_profile.get("bmi", 0)
        age = user_profile.get("age", 30)
        gender = user_profile.get("gender", "男")
        crowd = user_profile.get("crowd_type", "普通人")

        # 构造 profile 字符串
        profile_str = f"年龄{age}岁，{gender}，BMI{bmi:.1f}，人群标签{crowd}"
        if chronic_diseases:
            profile_str += f"，慢病：{'、'.join(chronic_diseases)}"

        # 知识库检索
        kb_context = ExerciseAdviceAgent.get_kb_context(f"{crowd} {goal} 运动建议")

        prompt = EXERCISE_ADVICE_PROMPT + f"\n\n用户档案：{profile_str}\n运动目标：{goal}\n运动偏好：{preferences}"
        if kb_context:
            prompt += f"\n{kb_context}"

        messages = [
            {"role": "system", "content": "你是专业运动健康指导专家。只输出JSON。"},
            {"role": "user", "content": prompt},
        ]

        parsed = ExerciseAdviceAgent.chat_json(messages)
        if parsed and "weekly_schedule" in parsed:
            parsed["user_profile"] = profile_str
            # 安全提示确定性补齐：模型漏写的安全底线在这里补上（幂等）
            ExerciseAdviceAgent._ensure_crowd_precautions(parsed, crowd, chronic_diseases)
            # 添加免责声明
            precautions = parsed.get("precautions") or []
            if isinstance(precautions, str):
                precautions = [precautions]
            else:
                precautions = list(precautions)
            disclaimer = BaseAgent.add_disclaimer("")
            if disclaimer:
                precautions.append(disclaimer)
                parsed["precautions"] = precautions
            return parsed

        raise ValueError("运动建议生成失败")


agent = ExerciseAdviceAgent()
