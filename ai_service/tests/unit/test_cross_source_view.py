# -*- coding: utf-8 -*-
"""跨来源并列展示的产物与规则（docs/179）。

这里只测可复现的纯逻辑；浏览器与后端链路由 verify_cross_source_api.js 覆盖。
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "ai_service"))
sys.path.insert(0, str(REPO / "ai_service" / "scripts"))

STAGING = REPO / "test_results" / "s1-staging" / "food_staging.db"
RAW = (REPO / "test_results" / "s2-usda-foundation-20261029" /
       "FoodData_Central_foundation_food_json_2026-10-29.json")
USDA_DIR = REPO / "test_results" / "s9-usda-fiber"
OUT_DIR = REPO / "test_results" / "s9-cross-source"
HAS = all(p.exists() for p in (STAGING, RAW, USDA_DIR / "chart-input.json",
                               OUT_DIR / "cross-source-assessment.json"))


def load(name, script):
    spec = importlib.util.spec_from_file_location(name, REPO / "ai_service" / "scripts" / script)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.skipif(not HAS, reason="缺 USDA 产物")
def test_usda_source_has_no_standard_deviation_and_marks_derived_value():
    """USDA 侧没有标准差 → 不能补 0；AS 那条必须标成派生。"""
    mod = load("build_usda_chart", "build_usda_chart.py")
    result = mod.load_records(STAGING, RAW)
    assert len(result["records"]) == 5
    assert result["excluded"] == []
    assert all(r["standardDeviation"] is None for r in
               json.loads((USDA_DIR / "chart-input.json").read_text(encoding="utf-8")))
    derived = [r for r in result["records"] if r["isDerived"]]
    assert len(derived) == 1
    assert derived[0]["foodId"] == "746764"
    assert derived[0]["derivationCode"] == "AS"


@pytest.mark.skipif(not HAS, reason="缺 USDA 产物")
def test_usda_chart_html_states_no_error_bars():
    html = (USDA_DIR / "chart.html").read_text(encoding="utf-8")
    assert "本圖無誤差棒" in html
    assert "不能補 0" in html
    assert "不是獨立實測值" in html
    assert "與 TFDA 圖表不可比較" in html


@pytest.mark.skipif(not HAS, reason="缺跨来源产物")
def test_assessment_has_seven_layers_and_separate_usage_verdicts():
    assessment = json.loads((OUT_DIR / "cross-source-assessment.json")
                            .read_text(encoding="utf-8"))
    assert len(assessment["layers"]) == 7
    usage = next(l for l in assessment["layers"] if l["layer"] == "用途")["usage"]
    assert usage["standaloneRecordDisplay"] is True
    assert usage["sideBySideEvidence"] is True
    assert usage["quantitativeComparison"] is False
    assert usage["imputation"] is False
    assert usage["nutritionRanking"] is False
    # 两个独立障碍都要写明
    assert len(assessment["twoIndependentBlockers"]) == 2


@pytest.mark.skipif(not HAS, reason="缺跨来源产物")
def test_side_by_side_page_keeps_two_blocks_and_no_comparison_conclusion():
    html = (OUT_DIR / "side-by-side.html").read_text(encoding="utf-8")
    assert html.count('src="data:image/png;base64,') == 2
    assert "不可定量比較" in html
    for phrase in ("不取平均", "不取最高", "不取差值", "不合併補值"):
        assert phrase in html
    # 不能有肯定式比较结论
    assert "高於 TFDA" not in html
    assert "平均 =" not in html
    assert "USDA 比 TFDA 更準" not in html


@pytest.mark.skipif(not HAS, reason="缺跨来源产物")
def test_usda_evidence_digest_is_self_consistent():
    """证据包摘要只能由 Python 算，且能与文件内容对上。"""
    mod = load("build_cross_source_view", "build_cross_source_view.py")
    ev = json.loads((OUT_DIR / "usda-chart-evidence.json").read_text(encoding="utf-8"))
    recomputed = mod.build_usda_evidence(USDA_DIR)
    assert recomputed["evidenceDigest"] == ev["evidenceDigest"]
    assert len(ev["caption"]) == 6
    assert "不可比較" in ev["caption"]["line6"]
    assert ev["unknowns"]["standardDeviation"]["status"] == "not_provided"
