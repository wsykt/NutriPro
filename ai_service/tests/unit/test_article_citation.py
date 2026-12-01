# -*- coding: utf-8 -*-
"""文章引用链路测试（docs/173）。

五条要点：
1. 图表有固定证据包，文章固定引用某个 evidenceDigest
2. 证据变更不静默替换
3. 证据缺失不裸图
4. 图注五条随图展示
5. 措辞边界：能说"所报数值最大"，不能说"最高/最健康"
"""

import importlib.util
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "ai_service"))

SCRIPT = REPO / "ai_service" / "scripts" / "build_article_citation.py"
CHART_DIR = REPO / "test_results" / "s3-minimal-dataset"
DB = REPO / "backend-health" / "data" / "health.db"
HAS = SCRIPT.exists() and (CHART_DIR / "chart.png").exists() and DB.exists()


def load_module():
    spec = importlib.util.spec_from_file_location("build_article_citation", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def evidence():
    if not HAS:
        pytest.skip("缺少脚本/图表/数据库")
    return load_module().build_chart_evidence(CHART_DIR)


@pytest.fixture(scope="module")
def article_copy(evidence):
    mod = load_module()
    article = mod.load_article(DB, mod.SOURCE_ARTICLE_ID)
    return mod.build_article_copy(article, evidence)


# ---------------------------------------------------------------- 证据包

@pytest.mark.skipif(not HAS, reason="缺少依赖产物")
def test_evidence_bundle_has_fixed_identity(evidence):
    assert evidence["chartId"] == "chart-tfda-fiber-veg-6"
    assert len(evidence["evidenceDigest"]) == 64
    assert evidence["chart"]["png"]["sha256"]
    assert evidence["source"]["sha256"]
    assert evidence["chartInputDigest"]


@pytest.mark.skipif(not HAS, reason="缺少依赖产物")
def test_evidence_records_carry_locators_and_state(evidence):
    assert len(evidence["records"]) == 6
    for rec in evidence["records"]:
        assert rec["lineNumber"] > 1
        assert "第" in rec["locator"]
        assert rec["sampleState"] == "生", "生熟状态应来自来源声明"
        assert rec["valuePer100g"] > 0
        assert rec["sampleCount"] >= 3


@pytest.mark.skipif(not HAS, reason="缺少依赖产物")
def test_evidence_keeps_unknowns_explicit(evidence):
    unknowns = evidence["unknowns"]
    assert unknowns["method"]["status"] == "unverified"
    assert unknowns["edibleBasis"]["status"] == "unclear"
    assert unknowns["standardDeviation"]["notConfirmed"]
    assert "不是信賴區間" in unknowns["standardDeviation"]["caption"]


@pytest.mark.skipif(not HAS, reason="缺少依赖产物")
def test_garlic_flagged_as_broad_alias(evidence):
    """青蒜的 Garlic 标为宽泛别名，仅供召回。"""
    garlic = next(r for r in evidence["records"] if r["foodId"] == "E2100201")
    note = garlic["englishNameNote"]
    assert note["flag"] == "broad_alias"
    assert "仅供召回" in note["note"]


# ---------------------------------------------------------------- 文章引用

@pytest.mark.skipif(not HAS, reason="缺少依赖产物")
def test_article_copy_is_marked_copy_and_unpublished(article_copy):
    assert article_copy["isCopy"] is True
    assert article_copy["notPublished"] is True
    assert article_copy["copyOfArticleId"] == 93


@pytest.mark.skipif(not HAS, reason="缺少依赖产物")
def test_article_refs_pin_evidence_digest(article_copy, evidence):
    ref = article_copy["chartRefs"][0]
    assert ref["chartId"] == evidence["chartId"]
    assert ref["evidenceDigest"] == evidence["evidenceDigest"]
    assert ref["evidenceVersion"] == evidence["evidenceVersion"]


# ---------------------------------------------------------------- 渲染

@pytest.mark.skipif(not HAS, reason="缺少依赖产物")
def test_caption_lines_all_present(article_copy, evidence):
    mod = load_module()
    html = mod.render_article(article_copy, evidence, "preview", CHART_DIR)
    for key in ("line1", "line2", "line3", "line4", "line5"):
        assert evidence["caption"][key] in html, key


@pytest.mark.skipif(not HAS, reason="缺少依赖产物")
def test_source_details_have_line_numbers_and_digest(article_copy, evidence):
    mod = load_module()
    html = mod.render_article(article_copy, evidence, "preview", CHART_DIR)
    assert "查看來源" in html
    assert "第 116528 行" in html
    assert evidence["evidenceDigest"][:24] in html


@pytest.mark.skipif(not HAS, reason="缺少依赖产物")
def test_drift_does_not_silently_replace(article_copy, evidence):
    mod = load_module()
    drifted = dict(evidence, evidenceDigest="0" * 64)
    html = mod.render_article(article_copy, drifted, "preview", CHART_DIR)
    assert "证据包已变更" in html
    assert article_copy["chartRefs"][0]["evidenceDigest"][:16] in html


@pytest.mark.skipif(not HAS, reason="缺少依赖产物")
def test_missing_evidence_shows_block_not_bare_chart(article_copy):
    mod = load_module()
    html = mod.render_article(article_copy, None, "preview", CHART_DIR)
    assert "证据不可用" in html
    assert "chart.png" not in html
    assert "<img" not in html.split("chart-missing")[0].split("<figure")[-1]


@pytest.mark.skipif(not HAS, reason="缺少依赖产物")
def test_export_inlines_chart(article_copy, evidence):
    mod = load_module()
    export = mod.render_article(article_copy, evidence, "export", CHART_DIR)
    assert "data:image/png;base64," in export
    assert 'src="chart.png"' not in export


# ---------------------------------------------------------------- 措辞

@pytest.mark.skipif(not HAS, reason="缺少依赖产物")
def test_allowed_wording_present(article_copy, evidence):
    mod = load_module()
    html = mod.render_article(article_copy, evidence, "preview", CHART_DIR)
    assert "这 6 条来源记录中，牛蒡所报数值最大" in html


@pytest.mark.skipif(not HAS, reason="缺少依赖产物")
def test_forbidden_wording_absent(article_copy, evidence):
    mod = load_module()
    html = mod.render_article(article_copy, evidence, "preview", CHART_DIR)
    for phrase in mod.WORDING_GUARD["forbidden"]:
        assert phrase not in html, phrase


@pytest.mark.skipif(not HAS, reason="缺少依赖产物")
def test_verification_scope_is_not_overclaimed(evidence):
    scope = evidence["verificationScope"]
    assert "與原始記錄及選樣條件一致" in scope
    assert "不代表醫學審核" in scope


# ---------------------------------------------------------------- 移动端

@pytest.mark.skipif(not HAS, reason="缺少依赖产物")
def test_mobile_chart_is_scrollable_not_shrunk(article_copy, evidence):
    """手机上不把整图缩到看不清：保底宽度 + 容器内横向滑动。"""
    mod = load_module()
    html = mod.render_article(article_copy, evidence, "preview", CHART_DIR)
    assert "min-width:560px" in html
    assert "overflow-x:auto" in html
    assert "左右滑动可查看完整图表" in html
