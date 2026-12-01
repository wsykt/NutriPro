# -*- coding: utf-8 -*-
"""人群安全提示补齐（services.safety_precautions）的回归测试。

这一层是**安全兜底**：运动方案漏掉「平衡训练/医生评估/低血糖处理」等提示，
不是文案问题而是真实风险。因此它的行为必须被钉住：

- 缺什么补什么；
- 已经写到的**不重复**（否则注意事项会变成噪音）；
- 输入异常时**安全跳过**，绝不因为兜底层让主链路失败。
"""

from services.safety_precautions import ensure_crowd_precautions


class TestEnsureCrowdPrecautions:

    def test_elderly_gap_is_filled(self):
        parsed = {"precautions": ["运动前热身"]}
        out = ensure_crowd_precautions(parsed, "老年人", [])
        text = " ".join(out)
        assert "平衡" in text
        assert "医生" in text
        assert out[0] == "运动前热身", "原有条目必须保留且顺序不变"

    def test_idempotent(self):
        parsed = {"precautions": ["运动前热身"]}
        first = ensure_crowd_precautions(parsed, "老年人", [])
        second = ensure_crowd_precautions(parsed, "老年人", [])
        assert first == second, "重复调用不得继续追加"

    def test_existing_keywords_are_not_duplicated(self):
        parsed = {"precautions": ["避免憋气", "运动前后测血压"]}
        out = ensure_crowd_precautions(parsed, "高血压", ["高血压"])
        text = " ".join(out)
        assert text.count("憋气") == 1
        assert text.count("测血压") == 1
        assert "保暖" in text, "未覆盖的要点仍应补齐"

    def test_diabetes_covers_hypoglycemia_and_feet(self):
        out = ensure_crowd_precautions({"precautions": []}, "糖尿病", [])
        text = " ".join(out)
        for kw in ("血糖", "低血糖", "足部", "餐后"):
            assert kw in text

    def test_pregnancy_string_precautions(self):
        parsed = {"precautions": "注意休息"}
        out = ensure_crowd_precautions(parsed, "孕妇", [])
        assert out[0] == "注意休息"
        assert any("仰卧起坐" in x for x in out)

    def test_chronic_disease_alone_triggers(self):
        # 人群是普通人，但慢病列了高血压 → 仍要补高血压禁忌
        out = ensure_crowd_precautions({"precautions": []}, "普通成人", ["高血压"])
        assert any("血压" in x for x in out)

    def test_unknown_crowd_is_noop(self):
        parsed = {"precautions": ["热身"]}
        out = ensure_crowd_precautions(parsed, "普通人", [])
        assert out == ["热身"]

    def test_non_dict_is_safe(self):
        assert ensure_crowd_precautions(None, "老年人", []) == []
        assert ensure_crowd_precautions("文本", "老年人", []) == []

    def test_model_precautions_preserved_and_additions_bounded(self):
        originals = [f"已有{i}" for i in range(7)]
        parsed = {"precautions": list(originals)}
        out = ensure_crowd_precautions(parsed, "老年人", ["高血压", "糖尿病"], max_items=8)
        assert out[:7] == originals, "模型原有注意事项不能被挤掉"
        assert len(out) > len(originals)
        assert len(out) - len(originals) <= 8

    def test_long_crowd_name_matches(self):
        out = ensure_crowd_precautions({"precautions": []}, "老年人(65岁以上)", [])
        assert any("平衡" in x for x in out)
