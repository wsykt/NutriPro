"""语音文本解析 Agent

将语音/OCR 口语化文本转换为结构化食物项。
降级走 local_fallback_engine.py（由 orchestrator 统一处理）
"""

import re

from agent.base import BaseAgent
from agent.write_intent import _parse_amount_number
from constants.food_units import (
    FOOD_DEFAULT_WEIGHT, ITEM_GRAM_PER_UNIT, MEASURE_WORDS_MAP, UNIT_TO_GRAMS,
    portion_basis,
)

VOICE_TEXT_PARSE_PROMPT = """你是饮食语音文本解析Agent。
输入：浏览器语音识别得到的口语化饮食描述，存在倒装、简称、语序混乱。

规则：
仅提取原话中的食物名称，保留原词以便程序在原文中匹配份量。
无关内容丢弃，克重由程序处理。
输出JSON：{"items":[{"food_name":"米饭"},{"food_name":"红烧肉"}]}"""

# 兼容旧名称（供外部引用）
QUANTITY_MAP = FOOD_DEFAULT_WEIGHT
_NUMBER = r"(?:\d+(?:\.\d+)?|[零一二两三四五六七八九十半]+)"
# 片：UNIT_TO_GRAMS 已不再给全局值，但仍需被识别为量词，否则"两片面包"
# 会被当成没有份量而落回 FOOD_DEFAULT_WEIGHT（面包=80g）——比 15g 更离谱。
_UNITS = "|".join(sorted((*UNIT_TO_GRAMS, "片", "把", "听", "串"), key=len, reverse=True))
_EXPLICIT_UNITS = {"千克": 1000, "公斤": 1000, "kg": 1000, "斤": 500, "两": 50, "克": 1, "g": 1}
_EXPLICIT_AMOUNT = rf"(?P<qty>{_NUMBER})\s*(?P<measure>{'|'.join(_EXPLICIT_UNITS)})"
_PORTION_AMOUNT = rf"({_NUMBER})\s*({_UNITS})"


class VoiceTextParseAgent(BaseAgent):

    @staticmethod
    def _fill_weight_by_quantity(text: str, items: list) -> list:
        """由原文重量或已有份量表取值，无法定位时留待手填。"""
        for item in items:
            name = str(item.get("food_name") or "").strip()
            food = re.escape(name)
            item.update(weight=None, weight_source="unspecified")
            if not name or name not in text:
                continue
            exact = re.search(rf"{_EXPLICIT_AMOUNT}\s*(?:的\s*)?{food}", text, re.IGNORECASE)
            if not exact:
                exact = re.search(rf"{food}\s*{_EXPLICIT_AMOUNT}(?=\s*(?:$|[，,。；;、+和]))",
                                  text, re.IGNORECASE)
            if exact:
                qty = _parse_amount_number(exact["qty"])
                if qty is not None and qty > 0:
                    unit = exact["measure"].lower()
                    item.update(weight=qty * _EXPLICIT_UNITS[unit], weight_source="stated")
                continue
            portion = re.search(rf"{_PORTION_AMOUNT}\s*(?:的\s*)?{food}", text)
            unit = portion[2] if portion else ""
            qty = _parse_amount_number(portion[1]) if portion else 1
            measure = f"一{unit}" if unit else ""
            if unit == "片":
                # 一片的重量随食物/包装变化（全麦面包 50g/包有 1片=50g / 25g 两种口径），
                # 这里只折算登记了唯一口径的食物；其余留空重量交给用户填（docs/330）。
                basis = portion_basis(name, "片")
                options = (basis or {}).get("options") or ()
                if len(options) == 1 and qty is not None and qty > 0:
                    item.update(weight=qty * float(options[0]["grams"]),
                                weight_source="estimated")
                continue
            named_weight = MEASURE_WORDS_MAP.get(measure + name)
            default_weight = FOOD_DEFAULT_WEIGHT.get(name) or ITEM_GRAM_PER_UNIT.get(name)
            if default_weight and unit.startswith(("小", "大")):
                named_weight = named_weight or MEASURE_WORDS_MAP.get(measure)
            if named_weight and portion[1] == "半":
                half_weight = MEASURE_WORDS_MAP.get(f"半{unit}")
                if half_weight:
                    named_weight = 2 * half_weight
            weight = named_weight or default_weight
            if weight is not None and qty is not None and qty > 0:
                item.update(weight=qty * weight, weight_source="estimated")
        return items

    @staticmethod
    def fallback_items(text: str) -> list:
        items = []
        for clause in re.split(r"[，,。.；;、+]|和", text):
            name = re.sub(r"^.*?(?:吃了|喝了|吃|喝)", "", clause.strip())
            name = re.sub(rf"^(?:{_EXPLICIT_AMOUNT}|{_PORTION_AMOUNT})\s*(?:的)?", "", name)
            name = re.sub(rf"\s*{_EXPLICIT_AMOUNT}$", "", name).strip()
            if name:
                items.append({"food_name": name})
        return VoiceTextParseAgent._fill_weight_by_quantity(text, items[:5])

    @staticmethod
    def parse(text: str) -> dict:
        messages = [
            {"role": "system", "content": "你是一个饮食语音文本解析专家。只输出JSON。"},
            {"role": "user", "content": VOICE_TEXT_PARSE_PROMPT + f"\n\n用户语音文本：{text}"},
        ]

        parsed = VoiceTextParseAgent.chat_json(messages)
        items = parsed.get("items", [])
        if not items:
            # LLM 未识别出食物项（网络/解析失败被 chat_json 吞掉）→ 抛异常交给
            # orchestrator 走本地兜底引擎，避免"空结果"被持久化缓存污染后续请求
            raise ValueError("语音解析未识别到食物项")
        items = VoiceTextParseAgent._fill_weight_by_quantity(text, items)

        return {"items": items}


agent = VoiceTextParseAgent()
