# -*- coding: utf-8 -*-
"""图表构建：核对、排序、图注边界，以及"换营养素只改配置"的复用性（docs/172/176）。

四条要点：
1. 逐条核对不过就排除，不找替代项凑数
2. 状态由 `內容物描述` 声明，不由筛选规则补出来
3. 标准差要能对上同一条观察，图注不得解释成置信区间
4. 排序按编号，不做营养高低排名

新增（docs/176）：换分析项只换规格；轴装不下误差棒要报错不能裁切；
图表一的输出必须逐字节不变（摘要一变，已登记的证据就作废）。
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "ai_service"))

SCRIPT = REPO / "ai_service" / "scripts" / "build_chart.py"
LEGACY = REPO / "ai_service" / "scripts" / "build_minimal_chart.py"
CSV = REPO / "test_results" / "s2-tfda-20261102" / "20_2.csv"
FIBER = "chart-tfda-fiber-veg-6"
CALCIUM = "chart-tfda-calcium-veg-6"
HAS = SCRIPT.exists() and CSV.exists()


def load_module():
    spec = importlib.util.spec_from_file_location("build_chart", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fiber_spec():
    from services.chart_spec import load_spec
    return load_spec(FIBER)


def calcium_spec():
    from services.chart_spec import load_spec
    return load_spec(CALCIUM)


# ---------------------------------------------------------------- 核对

@pytest.mark.skipif(not HAS, reason="缺少脚本或 TFDA 产物")
def test_all_six_records_verify():
    mod = load_module()
    result = mod.verify(CSV, fiber_spec())
    assert len(result["records"]) == 6
    assert result["excluded"] == []


@pytest.mark.skipif(not HAS, reason="缺少脚本或 TFDA 产物")
def test_every_record_declares_raw_state():
    """生熟状态来自 內容物描述 的声明，不是推断。"""
    mod = load_module()
    for rec in mod.verify(CSV, fiber_spec())["records"]:
        assert "樣品狀態:生" in rec["description"]
        assert "前處理描述" in rec["description"]


@pytest.mark.skipif(not HAS, reason="缺少脚本或 TFDA 产物")
def test_records_carry_file_digest_and_locator():
    mod = load_module()
    result = mod.verify(CSV, fiber_spec())
    assert len(result["fileSha256"]) == 64
    for rec in result["records"]:
        assert rec["contentVersionDigest"] == result["fileSha256"]
        assert "20_2.csv 第" in rec["locator"]
        assert rec["lineNumber"] > 1


@pytest.mark.skipif(not HAS, reason="缺少脚本或 TFDA 产物")
def test_all_checks_pass_per_record():
    mod = load_module()
    spec = fiber_spec()
    for rec in mod.verify(CSV, spec)["records"]:
        assert all(c["pass"] for c in rec["checks"]), rec["checks"]
        assert rec["sampleCount"] >= spec["selection"]["minSampleCount"]
        assert rec["unit"] == spec["selection"]["expectedUnit"]


def test_missing_row_is_excluded_not_replaced(tmp_path):
    """找不到行就排除，不拿别的顶上。"""
    mod = load_module()
    fake = tmp_path / "fake.csv"
    fake.write_text(
        "食品分類,資料類別,整合編號,樣品名稱,俗名,樣品英文名稱,內容物描述,廢棄率,"
        "分析項分類,分析項,含量單位,每100克含量,樣本數,標準差,每單位含量,每單位重,每單位重含量\n",
        encoding="utf-8-sig")
    result = mod.verify(fake, fiber_spec())
    assert result["records"] == []
    assert len(result["excluded"]) == 6
    assert all("找不到" in e["reason"] for e in result["excluded"])


# ---------------------------------------------------------------- 绘图输入

@pytest.mark.skipif(not HAS, reason="缺少脚本或 TFDA 产物")
def test_chart_input_sorted_by_id_not_by_value():
    """排序按整合編號固定，不是按数值高低。"""
    mod = load_module()
    rows = mod.build_chart_input(mod.verify(CSV, fiber_spec()))
    ids = [r["foodId"] for r in rows]
    assert ids == sorted(ids)
    values = [r["valuePer100g"] for r in rows]
    assert values != sorted(values, reverse=True), "不得按数值排序"


@pytest.mark.skipif(not HAS, reason="缺少脚本或 TFDA 产物")
def test_chart_input_bounds_are_mean_plus_minus_sd():
    mod = load_module()
    for row in mod.build_chart_input(mod.verify(CSV, fiber_spec())):
        assert row["lower"] == round(row["valuePer100g"] - row["standardDeviation"], 2)
        assert row["upper"] == round(row["valuePer100g"] + row["standardDeviation"], 2)


# ---------------------------------------------------------------- 图注边界

@pytest.mark.skipif(not HAS, reason="缺少脚本或 TFDA 产物")
def test_caption_states_sd_is_not_confidence_interval():
    mod = load_module()
    spec = fiber_spec()
    verified = mod.verify(CSV, spec)
    html = mod.render_html(mod.build_chart_input(verified), verified, spec)
    assert "誤差棒表示來源提供的標準差，不是信賴區間" in html
    assert "測定方法未核" in html
    assert "不代表資料品質已通過" in html
    assert "不是營養高低排名" in html
    assert "SHA256" in html


@pytest.mark.skipif(not HAS, reason="缺少脚本或 TFDA 产物")
def test_caption_does_not_claim_publication_date():
    """获取日期不能当发布日期。"""
    mod = load_module()
    spec = fiber_spec()
    verified = mod.verify(CSV, spec)
    html = mod.render_html(mod.build_chart_input(verified), verified, spec)
    assert "2026-11-02" not in html
    assert "未標明發布版次" in html


# ---------------------------------------------------------------- 复用性

@pytest.mark.skipif(not HAS, reason="缺少脚本或 TFDA 产物")
def test_second_analyte_reuses_same_code_with_other_spec():
    """换营养素只换规格：同一份代码、同一批食物、不同分析项与单位。"""
    mod = load_module()
    fiber = mod.verify(CSV, fiber_spec())
    calcium = mod.verify(CSV, calcium_spec())

    assert len(calcium["records"]) == 6 and calcium["excluded"] == []
    assert {r["foodId"] for r in calcium["records"]} == {r["foodId"] for r in fiber["records"]}
    assert {r["unit"] for r in calcium["records"]} == {"mg"}
    assert {r["analyte"] for r in calcium["records"]} == {"鈣"}
    # 同一来源文件 → 同一内容摘要
    assert calcium["fileSha256"] == fiber["fileSha256"]
    # 行号必须不同（不同分析项在不同行）
    assert {r["lineNumber"] for r in calcium["records"]} != {r["lineNumber"] for r in fiber["records"]}


@pytest.mark.skipif(not HAS, reason="缺少脚本或 TFDA 产物")
def test_auto_axis_covers_error_bars():
    """自动轴必须容得下最大的误差棒上界，否则会裁掉离散度。"""
    from services.chart_spec import resolve_axis
    mod = load_module()
    spec = calcium_spec()
    rows = mod.build_chart_input(mod.verify(CSV, spec))
    axis = resolve_axis(spec, rows)

    assert axis["source"] == "auto"
    assert axis["max"] >= max(r["upper"] for r in rows)
    assert axis["ticks"][0] == 0
    assert axis["ticks"][-1] >= max(r["upper"] for r in rows)


@pytest.mark.skipif(not HAS, reason="缺少脚本或 TFDA 产物")
def test_explicit_axis_too_small_raises_instead_of_clipping():
    """规格给的轴装不下误差棒 → 报错，不静默裁切。"""
    mod = load_module()
    spec = calcium_spec()
    spec["axis"] = {"max": 100, "ticks": [0, 50, 100]}
    verified = mod.verify(CSV, spec)
    rows = mod.build_chart_input(verified)
    with pytest.raises(ValueError, match="超出轴范围"):
        mod.render_html(rows, verified, spec)


def test_spec_missing_required_field_is_rejected(tmp_path):
    from services.chart_spec import load_spec
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"chartId": "x", "datasetId": "d"}), encoding="utf-8")
    with pytest.raises(ValueError, match="缺少字段"):
        load_spec(str(bad))


def test_spec_with_empty_food_list_is_rejected(tmp_path):
    from services.chart_spec import load_spec
    good = json.loads((REPO / "ai_service" / "config" / "charts" / f"{FIBER}.json")
                      .read_text(encoding="utf-8"))
    good["selection"]["foodIds"] = []
    path = tmp_path / "empty.json"
    path.write_text(json.dumps(good, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="foodIds 为空"):
        load_spec(str(path))


@pytest.mark.skipif(not HAS, reason="缺少脚本或 TFDA 产物")
def test_fiber_output_is_stable_across_refactor(tmp_path):
    """配置化之后，图表一的 HTML 必须与 docs/172 的产物逐字节一致。

    摘要一变，已登记的证据就作废 —— 这条是防"重构悄悄改了图"。
    """
    mod = load_module()
    spec = fiber_spec()
    result = mod.build(spec, CSV, tmp_path)
    assert result["ok"]

    baseline = REPO / "test_results" / "s3-minimal-dataset" / "chart.html"
    if not baseline.exists():
        pytest.skip("缺少基线产物")
    assert (tmp_path / "chart.html").read_text(encoding="utf-8") == \
        baseline.read_text(encoding="utf-8")


def test_legacy_entry_still_exists():
    """docs/172 的命令入口要还在，只是内部改为委托。"""
    assert LEGACY.exists()
    assert "build_chart" in LEGACY.read_text(encoding="utf-8")


# ---------------------------------------------------------------- 显式换版（docs/177）

V110 = "chart-tfda-fiber-veg-6-v110"
CHART1_DIR = REPO / "test_results" / "s3-minimal-dataset"
V110_DIR = REPO / "test_results" / "s7-fiber-v110"
OLD_EVIDENCE = REPO / "test_results" / "s4-article-citation" / "chart-evidence.json"
NEW_EVIDENCE = REPO / "test_results" / "s7-article-citation" / "chart-evidence.json"


def test_two_specs_share_chart_id_but_not_version():
    """同一 chartId 的两个版本并存，不是"后写的赢"。"""
    from services.chart_spec import load_spec
    old, new = load_spec(FIBER), load_spec(V110)
    assert old["chartId"] == new["chartId"] == "chart-tfda-fiber-veg-6"
    assert old["evidenceVersion"] == "1.0.0"
    assert new["evidenceVersion"] == "1.1.0"
    # 旧版两处措辞不一致（欠债），新版一致
    assert old["chartVersionNote"] != old["datasetVersionNote"]
    assert new["chartVersionNote"] == new["datasetVersionNote"]


def test_v110_clears_the_wording_debt():
    """v1.1.0 把图内与证据包的版本说明统一；旧版保持原样。"""
    from services.chart_spec import load_spec
    new = load_spec(V110)
    assert new["chartVersionNote"] == new["datasetVersionNote"]
    assert "本圖" not in new["chartVersionNote"]

    if not (CHART1_DIR / "chart.html").exists() or not (V110_DIR / "chart.html").exists():
        pytest.skip("缺图表产物")
    old_html = (CHART1_DIR / "chart.html").read_text(encoding="utf-8")
    new_html = (V110_DIR / "chart.html").read_text(encoding="utf-8")
    assert "本圖以檔案內容摘要定版" in old_html, "旧版基线不得被改动"
    assert "本圖以檔案內容摘要定版" not in new_html
    assert new["datasetVersionNote"] in new_html


def test_version_upgrade_changes_chart_and_digest():
    """换版是内容变更：HTML、PNG、证据摘要都应变；旧摘要必须原样保留。"""
    if not all(p.exists() for p in (
            CHART1_DIR / "chart.html", V110_DIR / "chart.html",
            CHART1_DIR / "chart.png", V110_DIR / "chart.png",
            OLD_EVIDENCE, NEW_EVIDENCE)):
        pytest.skip("缺版本产物")

    assert (CHART1_DIR / "chart.html").read_bytes() != (V110_DIR / "chart.html").read_bytes()
    assert (CHART1_DIR / "chart.png").read_bytes() != (V110_DIR / "chart.png").read_bytes()

    old_ev = json.loads(OLD_EVIDENCE.read_text(encoding="utf-8"))
    new_ev = json.loads(NEW_EVIDENCE.read_text(encoding="utf-8"))
    assert old_ev["evidenceVersion"] == "1.0.0"
    assert new_ev["evidenceVersion"] == "1.1.0"
    assert old_ev["evidenceDigest"] != new_ev["evidenceDigest"]
    assert old_ev["evidenceDigest"].startswith("4f0e4a88e70fc0cf"), \
        "旧版摘要变了，已登记的固定引用就作废了"
    # 数据没变，只是文案与版本变了
    assert [r["valuePer100g"] for r in old_ev["records"]] == \
           [r["valuePer100g"] for r in new_ev["records"]]
    assert [r["lineNumber"] for r in old_ev["records"]] == \
           [r["lineNumber"] for r in new_ev["records"]]


# ---------------------------------------------------------------- 换记录粒度（docs/178）

AVG = "chart-tfda-fiber-veg-avg-6"
AVG_DIR = REPO / "test_results" / "s8-fiber-avg-6"
AVG_EVIDENCE = REPO / "test_results" / "s8-article-citation" / "chart-evidence.json"


def test_avg_chart_changes_only_record_granularity():
    """第三张图只换「資料類別」一个维度，其他输入条件保持一致。"""
    from services.chart_spec import load_spec
    basic, avg = load_spec(FIBER)["selection"], load_spec(AVG)["selection"]
    for key in ("analyte", "category", "basisColumn", "expectedUnit", "minSampleCount"):
        assert basic[key] == avg[key], key
    assert basic["dataCategory"] == "樣品基本資料"
    assert avg["dataCategory"] == "樣品平均值"
    assert set(basic["foodIds"]).isdisjoint(set(avg["foodIds"]))

    mod = load_module()
    result = mod.verify(CSV, load_spec(AVG))
    assert len(result["records"]) == 6
    assert result["excluded"] == [], "未入选的 13 条不是被排除"


def test_extra_caption_lines_are_rule_based():
    """动态图注是规则：满足条件必然出现，不满足就不出现。"""
    from services.chart_spec import (STAT_OBJECT_NOTE, SD_ZERO_NOTE,
                                     extra_caption_lines, load_spec)
    fiber_rows = json.loads((CHART1_DIR / "chart-input.json").read_text(encoding="utf-8"))
    calcium_rows = json.loads((REPO / "test_results" / "s6-calcium-dataset" /
                               "chart-input.json").read_text(encoding="utf-8"))
    avg_rows = json.loads((AVG_DIR / "chart-input.json").read_text(encoding="utf-8"))

    assert extra_caption_lines(load_spec(FIBER)["selection"], fiber_rows) == []
    assert any("注意离散度" in x for x in
               extra_caption_lines(load_spec(CALCIUM)["selection"], calcium_rows))
    assert STAT_OBJECT_NOTE in extra_caption_lines(load_spec(AVG)["selection"], avg_rows)

    zero = [{"name": "x", "valuePer100g": 1.0, "unit": "g", "standardDeviation": 0.0}]
    lines = extra_caption_lines(load_spec(FIBER)["selection"], zero)
    assert SD_ZERO_NOTE in lines


def test_stat_object_note_is_identical_in_chart_and_evidence():
    """图内 HTML 与证据包必须来自同一个函数，措辞不得再漂移。"""
    from services.chart_spec import STAT_OBJECT_NOTE, load_spec
    if not (AVG_DIR / "chart.html").exists() or not AVG_EVIDENCE.exists():
        pytest.skip("缺第三张图产物")
    html = (AVG_DIR / "chart.html").read_text(encoding="utf-8")
    ev = json.loads(AVG_EVIDENCE.read_text(encoding="utf-8"))
    assert STAT_OBJECT_NOTE in html
    assert STAT_OBJECT_NOTE in ev["caption"].values()
    assert len(ev["caption"]) == 6, "固定 5 行 + 统计对象 1 行"


def test_exclude_patterns_actually_take_effect():
    """之前规格里写了排除词但构建器不读；现在必须真的排除。

    反例：把「平均值」放进排除词表，这 6 条名称全命中 → 全部排除、不出图。
    """
    import tempfile
    from services.chart_spec import load_spec
    mod = load_module()
    spec = load_spec(AVG)
    spec["selection"]["excludeNamePatterns"] = ["平均值"]
    result = mod.verify(CSV, spec)
    assert result["records"] == []
    assert len(result["excluded"]) == 6
    assert all("命中排除词" in e["reason"] for e in result["excluded"])

    built = mod.build(spec, CSV, Path(tempfile.mkdtemp()))
    assert built["ok"] is False
    assert built["reason"] == "no_records"
