# -*- coding: utf-8 -*-
"""图表块（```chart）校验防回归

背景（本测试存在的理由）
------------------------
正文里的图表是"模型写数据、前端画 SVG"。这条链路有一个静默失败点：

    chart 块解析失败 → renderMarkdown 退回 <pre><code> → 读者看到一堆反引号

生成侧此前不做任何校验，等于**把"模型有没有写歪"交给读者的眼睛**。
本模块把这事前移到 stage3：解析不了就报错，缺 title/source 就报错，
区间图丢上限就报错。

四个最容易漏的点，各配一条用例：
1. **type 写在数据后面**：一遍扫描会把 range 的三列截成两列，上限静默丢失
2. **图表放进 COMMON 区**：速读卡由该区拼成，会跟着出现图表，与"0 张"冲突
3. **全角分隔符**：模型常用「｜」「：」，前端只认半角，不归一就整块退化
4. **缺口径（basis）**：同一个 35 是每 100 克还是每一份差一个量级，
   没有口径的图不许发布（docs/12 第 6 节第 3 条）
"""

from __future__ import annotations

import pytest

from services.chart_lint import (
    BASIS_CANONICAL,
    build_prompt_rules,
    canonical_basis,
    chart_placement,
    check_placement,
    lint_spec,
    lint_text,
    normalize_article,
    normalize_block,
    parse_block,
)


BAR = """type: bar
title: 每 100 克食物的蛋白质含量
unit: g
basis: 每100克可食部
source: 中国食物成分表（第 6 版）
黄豆（干） | 35
鸡胸肉 | 19.4
全脂牛奶 | 3"""


def wrap(body: str) -> str:
    return f"```chart\n{body}\n```"


class TestParse:
    def test_bar_rows(self):
        spec = parse_block(BAR)
        assert spec is not None
        assert spec["type"] == "bar"
        assert [r["label"] for r in spec["rows"]] == ["黄豆（干）", "鸡胸肉", "全脂牛奶"]
        assert spec["rows"][1]["value"] == pytest.approx(19.4)

    def test_range_keeps_upper_bound(self):
        spec = parse_block(
            "type: range\ntitle: 每日蛋白质\nunit: g/kg\nsource: 指南\n普通成人 | 1.0 | 1.2\n增肌 | 1.6 | 2.2"
        )
        assert spec is not None
        assert spec["rows"][1] == {"label": "增肌", "value": 1.6, "max": 2.2}

    def test_range_reversed_bounds_are_swapped(self):
        spec = parse_block("type: range\nunit: g\n甲 | 2.2 | 1.6\n乙 | 1.0 | 1.2")
        assert spec is not None
        assert (spec["rows"][0]["value"], spec["rows"][0]["max"]) == (1.6, 2.2)

    def test_range_row_without_upper_is_dropped(self):
        """只给下限的行必须丢掉：替作者补上限等于编数据"""
        spec = parse_block("type: range\nunit: g\n甲 | 1.0 | 1.2\n乙 | 2.0\n丙 | 3.0 | 3.5")
        assert spec is not None
        assert [r["label"] for r in spec["rows"]] == ["甲", "丙"]

    def test_type_after_data_still_parsed(self):
        """一遍扫描的典型坑：先按 bar 解析，range 的上限被截掉"""
        spec = parse_block("普通成人 | 1.0 | 1.2\n增肌 | 1.6 | 2.2\ntype: range\nunit: g/kg")
        assert spec is not None
        assert spec["type"] == "range"
        assert spec["rows"][1]["max"] == 2.2

    def test_single_row_is_not_a_chart(self):
        assert parse_block("type: bar\n黄豆 | 35") is None

    def test_single_row_parsable_when_rows_not_a_rendering_judgement(self):
        """行数下限是渲染判据：证据核对传 min_rows=1 时单行也要能解析。"""
        spec = parse_block("type: bar\n黄豆 | 35", min_rows=1)
        assert spec is not None
        assert [r["value"] for r in spec["rows"]] == [35.0]


class TestNormalize:
    def test_full_width_separators(self):
        out = normalize_block("type：bar\n黄豆（干）｜35\n鸡胸肉｜19.4")
        assert out.splitlines()[0] == "type: bar"
        assert "黄豆（干） | 35" in out

    def test_type_synonyms_fold(self):
        assert normalize_block("type: PIE").strip() == "type: donut"
        assert normalize_block("type: Column").strip() == "type: bar"

    def test_tabs_and_blank_lines_removed(self):
        out = normalize_block("type: bar\n\n\n黄豆\t| 35\n  \n鸡胸肉 | 19")
        assert out.splitlines() == ["type: bar", "黄豆 | 35", "鸡胸肉 | 19"]

    def test_article_only_touches_chart_blocks(self):
        md = "正文里的 ```代码``` 不能动\n\n" + wrap("type：bar\n黄豆｜35\n鸡胸肉｜19.4")
        out = normalize_article(md)
        assert "type: bar" in out
        assert "黄豆 | 35" in out
        # chart 之外的文本原样保留
        assert "正文里的 ```代码``` 不能动" in out

    def test_normalize_keeps_numbers(self):
        out = normalize_article(wrap("type: bar\nunit: g\n甲 | 1.60\n乙 | 2.20"))
        assert "1.60" in out and "2.20" in out


class TestLint:
    def test_valid_chart_passes(self):
        report = lint_text(wrap(BAR))
        assert report.ok
        assert report.total == 1
        assert not report.warnings

    def test_missing_source_is_error(self):
        report = lint_text(wrap("type: bar\ntitle: 对比\nunit: g\n甲 | 1\n乙 | 2"))
        assert not report.ok
        assert any("source" in e for e in report.errors)

    def test_missing_title_is_error(self):
        report = lint_text(wrap("type: bar\nunit: g\nsource: 指南\n甲 | 1\n乙 | 2"))
        assert any("title" in e for e in report.errors)

    def test_range_without_unit_is_error(self):
        report = lint_text(wrap("type: range\ntitle: 每日量\nsource: 指南\n甲 | 1 | 2\n乙 | 3 | 4"))
        assert any("unit" in e for e in report.errors)

    def test_unparsable_block_is_error_not_silence(self):
        report = lint_text(wrap("type: bar\ntitle: 空表\nsource: 指南"))
        assert not report.ok
        assert any("解析失败" in e for e in report.errors)

    def test_duplicate_labels(self):
        report = lint_text(wrap("type: bar\ntitle: 对比\nunit: g\nsource: 指南\n甲 | 1\n甲 | 2"))
        assert any("重复" in e for e in report.errors)

    def test_too_many_rows_is_warning(self):
        rows = "\n".join(f"食物{i} | {i + 1}" for i in range(10))
        report = lint_text(wrap(f"type: bar\ntitle: 长表\nunit: g\nbasis: 每份\nsource: 指南\n{rows}"))
        assert report.ok
        assert any("超过" in w for w in report.warnings)

    def test_donut_share_sum_warning(self):
        report = lint_text(wrap("type: donut\ntitle: 构成\nsource: 指南\n甲 | 50\n乙 | 30"))
        assert any("合计" in w for w in report.warnings)

    def test_donut_with_unit_is_not_forced_to_100(self):
        """写克数的环形图不该被要求合计 100"""
        report = lint_text(wrap("type: donut\ntitle: 来源\nunit: g\nsource: 指南\n甲 | 63\n乙 | 35"))
        assert not any("合计" in w for w in report.warnings)

    def test_no_chart_is_not_an_error_by_default(self):
        report = lint_text("纯文字，没有图表。")
        assert report.ok
        assert report.total == 0


class TestBasis:
    """口径（basis）硬校验：没写口径的图不许发布

    为什么是错误而不是提醒：`35` 在「每100克可食部」和「每份」下
    差一个量级，读者无法判断大小——这与"缺 source"同级，
    属于"这张图的数字不可读"，不是排版偏好。
    """

    def test_missing_basis_is_error(self):
        report = lint_text(wrap("type: bar\ntitle: 对比\nunit: g\nsource: 指南\n甲 | 1\n乙 | 2"))
        assert not report.ok
        assert any("basis" in e for e in report.errors)

    def test_basis_present_passes(self):
        spec = parse_block(BAR)
        assert spec is not None
        assert spec["basis"] == "每100克可食部"
        errors, _ = lint_spec(spec)
        assert errors == []

    @pytest.mark.parametrize("raw,expected", [
        ("每100克", "每100克可食部"),
        ("每 100 克", "每100克可食部"),
        ("每100g", "每100克可食部"),
        ("per 100g", "每100克可食部"),
        ("每100克（可食部）", "每100克可食部"),
        ("每天", "每日"),
        ("per day", "每日"),
        ("一份", "每份"),
        ("per serving", "每份"),
    ])
    def test_alias_folds_to_canonical(self, raw, expected):
        assert canonical_basis(raw) == expected

    def test_normalize_block_rewrites_basis(self):
        out = normalize_block("type: bar\nbasis：每100克\nsource: 指南")
        assert "basis: 每100克可食部" in out

    def test_unknown_basis_is_warning_not_error(self):
        """认不出的口径原样保留并提醒：可能是合理但罕见的写法，
        拦死它会把人工队列变成噪音（与 warnings 不阻断同一口径）"""
        report = lint_text(wrap("type: bar\ntitle: 对比\nunit: g\nbasis: 每周\nsource: 指南\n甲 | 1\n乙 | 2"))
        assert report.ok
        assert any("basis" in w for w in report.warnings)

    def test_canonical_values_are_three(self):
        assert BASIS_CANONICAL == ("每100克可食部", "每日", "每份")


class TestPlacement:
    def test_counts_by_section(self):
        text = (
            "【#COMMON_BEGIN#】\n共识\n【#COMMON_END#】\n"
            "【#DEEP_PLUS_BEGIN#】\n" + wrap(BAR) + "\n【#DEEP_PLUS_END#】\n"
            "【#DEBATE_ZONE_BEGIN#】\n" + wrap(BAR) + "\n【#DEBATE_ZONE_END#】"
        )
        assert chart_placement(text) == {"COMMON": 0, "DEEP_PLUS": 1, "DEBATE": 1}
        assert check_placement(text) == []

    def test_chart_in_common_is_flagged(self):
        """COMMON 区被速读卡继承：这里放图，速读卡就有图了"""
        text = "【#COMMON_BEGIN#】\n" + wrap(BAR) + "\n【#COMMON_END#】"
        problems = check_placement(text)
        assert len(problems) == 1
        assert "速读卡" in problems[0]

    def test_plain_text_has_no_placement_opinion(self):
        assert check_placement(wrap(BAR)) == []


class TestPromptRules:
    def test_rules_name_all_three_types(self):
        rules = build_prompt_rules()
        for token in ("bar", "donut", "range", "不得出现图表", "DEEP_PLUS"):
            assert token in rules

    def test_rules_state_source_is_required(self):
        assert "source 必填" in build_prompt_rules()

    def test_rules_require_basis_with_three_values(self):
        rules = build_prompt_rules()
        assert "basis 必填" in rules
        for v in ("每100克可食部", "每日", "每份"):
            assert v in rules


class TestStage3Integration:
    def test_stage3_counts_chart_errors(self):
        """stage3 的返回必须能把图表错误说清楚，而不是只给一句'有问题'"""
        from pipeline_v32 import stage3_validate

        article = "\n".join([
            "【#META#】", "标题：x", "【#ALL_INTRO#】", "引言",
            "【#SUMMARY_FAST#】", "摘要一", "【#SUMMARY_DEEP#】", "摘要二",
            "【#SUMMARY_ALL#】", "摘要三",
            "【#COMMON_BEGIN#】", "共识", "【#COMMON_END#】",
            "【#DEEP_PLUS_BEGIN#】", wrap("type: bar\ntitle: 缺来源\n甲 | 1\n乙 | 2"),
            "【#DEEP_PLUS_END#】",
            "【#DEBATE_ZONE_BEGIN#】", "争议", "【#DEBATE_ZONE_END#】",
            "【#CONCLUDE_FAST#】", "结论一", "【#CONCLUDE_DEEP#】", "结论二",
            "【#CONCLUDE_ALL#】", "结论三", "【#REF_LIST#】", "[1] 指南",
        ])
        result = stage3_validate(article, use_ollama=False, ollama_model="", tracker={})
        assert result["pass"] is False
        assert result["chart_total"] == 1
        assert any("source" in e for e in result["chart_errors"])

    def test_stage3_valid_chart_with_basis_passes(self):
        """口径补齐后同一张图应该过：basis 不能把本来合格的图拦死"""
        from pipeline_v32 import stage3_validate

        article = "\n".join([
            "【#META#】", "标题：x", "【#ALL_INTRO#】", "引言",
            "【#SUMMARY_FAST#】", "摘要一", "【#SUMMARY_DEEP#】", "摘要二",
            "【#SUMMARY_ALL#】", "摘要三",
            "【#COMMON_BEGIN#】", "共识", "【#COMMON_END#】",
            "【#DEEP_PLUS_BEGIN#】", wrap(BAR), "【#DEEP_PLUS_END#】",
            "【#DEBATE_ZONE_BEGIN#】", "争议", "【#DEBATE_ZONE_END#】",
            "【#CONCLUDE_FAST#】", "结论一", "【#CONCLUDE_DEEP#】", "结论二",
            "【#CONCLUDE_ALL#】", "结论三", "【#REF_LIST#】", "[1] 指南",
        ])
        result = stage3_validate(article, use_ollama=False, ollama_model="", tracker={})
        assert result["pass"] is True
        assert result["chart_errors"] == []


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))

class TestAdjacency:
    def test_two_charts_without_text_between_is_warned(self):
        report = lint_text(wrap(BAR) + "\n\n" + wrap(BAR))
        assert any("间隔" in w for w in report.warnings)

    def test_two_charts_with_enough_text_is_fine(self):
        filler = "这里是一段正文，" * 20
        report = lint_text(wrap(BAR) + "\n\n" + filler + "\n\n" + wrap(BAR))
        assert not any("间隔" in w for w in report.warnings)


class TestDegenerateRangeRepair:
    """docs/193 §5.1 的真实缺陷：range 图只有一行，或第二行是 1.62|1.62

    这两类图表闸门拦得对（前端成不了图 / 退化成零宽度带），但产物不可用。
    修法是在**生成侧**把不成立的 range 块改写成证据表，而不是放宽闸门：
    下面同时钉住"该改的改"和"不该改的一律不动"。
    """

    def test_single_row_range_becomes_evidence_table(self):
        from services.chart_lint import repair_degenerate_range_charts

        text = wrap("type: range\ntitle: 全天蛋白总量\nunit: g/kg/天\nbasis: 每日\n"
                    "source: ISSN立场声明（PMID:28642676）\n一般运动人群总量 | 1.4 | 2.0")
        repaired, report = repair_degenerate_range_charts(text)
        assert report["repaired"] == 1
        assert report["items"][0]["reason"] == "只有一组区间，单行图在前端成不了图"
        assert "```chart" not in repaired
        # 数字、单位、口径、来源原样保留
        assert "1.4—2.0" in repaired
        assert "g/kg/天" in repaired and "每日" in repaired
        assert "PMID:28642676" in repaired and "全天蛋白总量" in repaired

    def test_point_row_mixed_with_interval_becomes_evidence_table(self):
        from services.chart_lint import repair_degenerate_range_charts

        text = wrap("type: range\ntitle: 参考范围与转折点\nunit: g/kg\nbasis: 每日\n"
                    "source: PMID:28642676；PMID:28698222\n"
                    "运动成人总量 | 1.4 | 2.0\n去脂体重转折点 | 1.62 | 1.62")
        repaired, report = repair_degenerate_range_charts(text)
        assert report["items"][0]["reason"].startswith("区间与单点混排")
        assert "```chart" not in repaired
        assert "| 运动成人总量 | 1.4—2.0 | 区间 |" in repaired
        assert "| 去脂体重转折点 | 1.62 | 单点（上下界相同，不是区间） |" in repaired

    def test_all_points_range_becomes_evidence_table(self):
        from services.chart_lint import repair_degenerate_range_charts

        text = wrap("type: range\ntitle: 两个折点\nunit: g/kg\nbasis: 每日\nsource: 指南\n"
                    "甲 | 1.2 | 1.2\n乙 | 1.6 | 1.6")
        repaired, report = repair_degenerate_range_charts(text)
        assert report["repaired"] == 1
        assert "```chart" not in repaired

    def test_missing_upper_bound_is_preserved_not_invented(self):
        from services.chart_lint import repair_degenerate_range_charts

        text = wrap("type: range\ntitle: 区间\nunit: g\nbasis: 每日\nsource: 指南\n"
                    "甲 | 1.0 | 1.2\n乙 | 2.0")
        repaired, report = repair_degenerate_range_charts(text)
        assert report["repaired"] == 1
        # 缺上限的行保留为"缺上限"，不替作者补一个数
        assert "| 乙 | 2.0 | 缺上限 |" in repaired

    def test_valid_range_is_untouched(self):
        from services.chart_lint import repair_degenerate_range_charts

        text = wrap("type: range\ntitle: 每日量\nunit: g/kg\nbasis: 每日\nsource: 指南\n"
                    "普通成人 | 1.0 | 1.2\n增肌 | 1.6 | 2.2")
        repaired, report = repair_degenerate_range_charts(text)
        assert report["repaired"] == 0
        assert repaired == text

    def test_bar_chart_is_not_rewritten(self):
        """只有 range 的语义会退化；bar 单行仍交给闸门判失败，不在本层放行"""
        from services.chart_lint import repair_degenerate_range_charts

        text = wrap("type: bar\ntitle: 一种食物\nunit: g\nbasis: 每份\nsource: 指南\n黄豆 | 35")
        repaired, report = repair_degenerate_range_charts(text)
        assert report["repaired"] == 0
        assert repaired == text

    def test_empty_range_block_still_fails_gate(self):
        """一个数据行都没有时不能改成空表——那是用删图换通过"""
        from services.chart_lint import repair_degenerate_range_charts

        text = wrap("type: range\ntitle: 空图\nunit: g\nbasis: 每日\nsource: 指南")
        repaired, report = repair_degenerate_range_charts(text)
        assert report["repaired"] == 0
        assert not lint_text(repaired).ok

    def test_repair_is_idempotent(self):
        from services.chart_lint import repair_degenerate_range_charts

        text = wrap("type: range\ntitle: 单行\nunit: g\nbasis: 每日\nsource: 指南\n甲 | 1 | 2")
        first, _ = repair_degenerate_range_charts(text)
        second, report = repair_degenerate_range_charts(first)
        assert first == second
        assert report["repaired"] == 0

    def test_repaired_text_passes_chart_lint(self):
        from services.chart_lint import repair_degenerate_range_charts

        text = wrap("type: range\ntitle: 单行\nunit: g\nbasis: 每日\nsource: 指南\n甲 | 1 | 2")
        repaired, _ = repair_degenerate_range_charts(text)
        assert lint_text(repaired).ok

    def test_deixis_is_rewritten_when_no_chart_remains(self):
        """图改成表后，"图中区间…"必须跟着改，否则指空"""
        from services.chart_lint import fix_dangling_chart_deixis, repair_degenerate_range_charts

        text = wrap("type: range\ntitle: 单行\nunit: g\nbasis: 每日\nsource: 指南\n甲 | 1 | 2")
        text += "\n\n图中区间是推荐范围，不是个人阈值。"
        repaired, _ = repair_degenerate_range_charts(text)
        fixed, count = fix_dangling_chart_deixis(repaired)
        assert count == 1
        assert "表中区间是推荐范围" in fixed
        assert "图中" not in fixed

    def test_deixis_untouched_when_another_chart_remains(self):
        """篇内还有别的图时不动"图中"，避免误改指针"""
        from services.chart_lint import fix_dangling_chart_deixis

        text = "图中区间见下图。\n\n" + wrap("type: bar\ntitle: 保留\nunit: g\nbasis: 每日\nsource: 指南\n甲 | 1\n乙 | 2")
        fixed, count = fix_dangling_chart_deixis(text)
        assert count == 0
        assert fixed == text
