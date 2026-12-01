package com.health.service;

import com.health.entity.CandidateChartRef;
import com.health.entity.ChartEvidence;
import com.health.repository.CandidateChartRefRepository;
import com.health.repository.ChartEvidenceRepository;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Collections;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.*;

/**
 * 导出的图注完整性（docs/179）。
 *
 * <p>之前 exportHtml 把图注写死成 line1..line5，动态追加的第 6 行
 * （统计对象差异 / 离散度 / 跨来源不可比较）会被静默丢掉 —— 恰恰是最关键的边界说明。
 * 这里守住：全量输出、按数字排序、多图必须带不可比较声明。</p>
 */
class ChartEvidenceExportTest {

    private ChartEvidenceRepository evidenceRepo;
    private CandidateChartRefRepository refRepo;
    private ChartEvidenceService service;

    private static final byte[] ASSET = "fake-png".getBytes(StandardCharsets.UTF_8);
    private static final String ASSET_SHA = ChartEvidenceService.sha256(ASSET);
    private static final String DIGEST_A = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    private static final String DIGEST_B = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";

    @BeforeEach
    void setUp() {
        evidenceRepo = mock(ChartEvidenceRepository.class);
        refRepo = mock(CandidateChartRefRepository.class);
        service = new ChartEvidenceService(evidenceRepo, refRepo);
    }

    private ChartEvidence row(String chartId, String digest, String payloadJson) {
        ChartEvidence r = new ChartEvidence();
        r.setChartId(chartId);
        r.setEvidenceDigest(digest);
        r.setEvidenceVersion("1.0.0");
        r.setPayloadJson(payloadJson);
        r.setPayloadSha256(ChartEvidenceService.sha256(
                payloadJson.getBytes(StandardCharsets.UTF_8)));
        r.setChartAsset(ASSET);
        r.setChartAssetSha256(ASSET_SHA);
        r.setStatus(ChartEvidenceService.STATUS_ACTIVE);
        return r;
    }

    private CandidateChartRef ref(String chartId, String digest) {
        CandidateChartRef r = new CandidateChartRef();
        r.setCandidateId(1);
        r.setChartId(chartId);
        r.setEvidenceDigest(digest);
        r.setEvidenceVersion("1.0.0");
        r.setCreatedAt("2026-11-07T00:00:00");
        return r;
    }

    private String json(String captionBody) {
        return "{\"caption\":{" + captionBody + "},"
                + "\"source\":{\"datasetLabel\":\"USDA\",\"versionNote\":\"v\",\"sha256\":\"abc\"},"
                + "\"records\":[]}";
    }

    private void stubOne(String chartId, String digest, String payloadJson) {
        when(refRepo.findByCandidateIdOrderByIdAsc(1))
                .thenReturn(Collections.singletonList(ref(chartId, digest)));
        when(evidenceRepo.findByChartIdAndEvidenceDigest(chartId, digest))
                .thenReturn(Optional.of(row(chartId, digest, payloadJson)));
    }

    @Test
    @DisplayName("导出保留 line6：以前写死 5 行会丢掉跨来源不可比较声明")
    void exportKeepsDynamicCaptionLines() {
        stubOne("chart-usda-fiber-foundation-5", DIGEST_A,
                json("\"line1\":\"第一行\",\"line6\":\"與 TFDA 圖表不可比較\""));

        String html = service.exportHtml(1, "标题");
        assertTrue(html.contains("第一行"));
        assertTrue(html.contains("與 TFDA 圖表不可比較"),
                "第 6 行不能因为写死 line1..line5 而丢失");
    }

    @Test
    @DisplayName("图注按尾部数字排序：line2 必须在 line10 之前")
    void exportOrdersCaptionKeysNumerically() {
        stubOne("chart-a", DIGEST_A,
                json("\"line1\":\"L1\",\"line2\":\"L2\",\"line10\":\"L10\""));

        String html = service.exportHtml(1, "标题");
        assertTrue(html.indexOf("L2") < html.indexOf("L10"),
                "字典序会把 line10 排到 line2 前面");
    }

    @Test
    @DisplayName("一个候选挂两张不同来源的图时，导出必须带不可比较声明")
    void exportAddsCrossSourceBannerForMultipleRefs() {
        String payloadA = json("\"line1\":\"TFDA\"");
        String payloadB = json("\"line1\":\"USDA\"");
        when(refRepo.findByCandidateIdOrderByIdAsc(1)).thenReturn(Arrays.asList(
                ref("chart-tfda", DIGEST_A), ref("chart-usda", DIGEST_B)));
        when(evidenceRepo.findByChartIdAndEvidenceDigest("chart-tfda", DIGEST_A))
                .thenReturn(Optional.of(row("chart-tfda", DIGEST_A, payloadA)));
        when(evidenceRepo.findByChartIdAndEvidenceDigest("chart-usda", DIGEST_B))
                .thenReturn(Optional.of(row("chart-usda", DIGEST_B, payloadB)));

        String html = service.exportHtml(1, "标题");
        assertTrue(html.contains("跨來源並列展示 · 不可定量比較"));
        assertTrue(html.contains("不取平均"));
        // 两张图都内联
        int first = html.indexOf("data:image/png;base64,");
        assertTrue(first > -1);
        assertTrue(html.indexOf("data:image/png;base64,", first + 1) > -1);
    }

    @Test
    @DisplayName("只有一张图时不显示跨来源声明，避免误报")
    void exportHasNoBannerForSingleRef() {
        stubOne("chart-tfda", DIGEST_A, json("\"line1\":\"TFDA\""));
        String html = service.exportHtml(1, "标题");
        assertFalse(html.contains("跨來源並列展示"));
    }
}
