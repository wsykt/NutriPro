package com.health.service;

import com.health.entity.CandidateChartRef;
import com.health.entity.ChartEvidence;
import com.health.repository.CandidateChartRefRepository;
import com.health.repository.ChartEvidenceRepository;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.*;

/**
 * 图表证据服务的三条硬规则（docs/175）。
 *
 * <ol>
 *   <li>不可变性：同一 (chartId, digest) 内容不同 → 拒绝覆盖</li>
 *   <li>固定引用：新版本存在不影响旧引用</li>
 *   <li>异常阻断：缺失/撤回/摘要不符 → 阻断且不给图</li>
 * </ol>
 */
class ChartEvidenceServiceTest {

    private ChartEvidenceRepository evidenceRepo;
    private CandidateChartRefRepository refRepo;
    private ChartEvidenceService service;

    private static final byte[] ASSET = "fake-png-bytes".getBytes(StandardCharsets.UTF_8);
    private static final String ASSET_SHA = ChartEvidenceService.sha256(ASSET);

    @BeforeEach
    void setUp() {
        evidenceRepo = mock(ChartEvidenceRepository.class);
        refRepo = mock(CandidateChartRefRepository.class);
        service = new ChartEvidenceService(evidenceRepo, refRepo);
        when(evidenceRepo.save(any(ChartEvidence.class)))
                .thenAnswer(inv -> inv.getArgument(0));
        when(refRepo.save(any(CandidateChartRef.class)))
                .thenAnswer(inv -> inv.getArgument(0));
    }

    /** Java 8 没有 String.repeat。 */
    private static String zeros(int n) {
        StringBuilder sb = new StringBuilder(n);
        for (int i = 0; i < n; i++) {
            sb.append('0');
        }
        return sb.toString();
    }

    private Map<String, Object> payload(String chartId, String digest, String version,
                                        String assetSha) {
        Map<String, Object> png = new LinkedHashMap<String, Object>();
        png.put("sha256", assetSha);
        Map<String, Object> chart = new LinkedHashMap<String, Object>();
        chart.put("png", png);
        Map<String, Object> p = new LinkedHashMap<String, Object>();
        p.put("chartId", chartId);
        p.put("evidenceDigest", digest);
        p.put("evidenceVersion", version);
        p.put("chart", chart);
        p.put("caption", Collections.singletonMap("line1", "誤差棒表示來源提供的標準差"));
        p.put("records", Collections.emptyList());
        return p;
    }

    private Map<String, Object> body(Map<String, Object> payload, byte[] asset) {
        Map<String, Object> b = new LinkedHashMap<String, Object>();
        b.put("payload", payload);
        b.put("assetBase64", Base64.getEncoder().encodeToString(asset));
        return b;
    }

    // ---------------------------------------------------------------- 注册

    @Test
    @DisplayName("资源摘要不符：注册被拒")
    void rejectsAssetDigestMismatch() {
        Map<String, Object> p = payload("c1", "d1", "1.0.0", zeros(64));
        IllegalArgumentException ex = assertThrows(IllegalArgumentException.class,
                () -> service.register(body(p, ASSET)));
        assertTrue(ex.getMessage().contains("资源摘要不符"));
    }

    @Test
    @DisplayName("首次注册：写入 active 证据")
    void registersNewEvidence() {
        Map<String, Object> p = payload("c1", "d1", "1.0.0", ASSET_SHA);
        when(evidenceRepo.findByChartIdAndEvidenceDigest("c1", "d1"))
                .thenReturn(Optional.empty());

        Map<String, Object> result = service.register(body(p, ASSET));

        assertEquals("registered", result.get("status"));
        verify(evidenceRepo).save(any(ChartEvidence.class));
    }

    @Test
    @DisplayName("不可变性：同 digest 载荷不同 → 拒绝覆盖")
    void rejectsPayloadChangeForSameDigest() {
        Map<String, Object> original = payload("c1", "d1", "1.0.0", ASSET_SHA);
        ChartEvidence stored = storedEvidence("c1", "d1", "1.0.0", original, ASSET);
        when(evidenceRepo.findByChartIdAndEvidenceDigest("c1", "d1"))
                .thenReturn(Optional.of(stored));

        Map<String, Object> tampered = payload("c1", "d1", "1.0.0", ASSET_SHA);
        tampered.put("caption", Collections.singletonMap("line1", "被改过的图注"));

        IllegalStateException ex = assertThrows(IllegalStateException.class,
                () -> service.register(body(tampered, ASSET)));
        assertTrue(ex.getMessage().contains("不可变性冲突"));
        verify(evidenceRepo, never()).save(any(ChartEvidence.class));
    }

    @Test
    @DisplayName("不可变性：同 digest 资源不同 → 拒绝覆盖")
    void rejectsAssetChangeForSameDigest() {
        Map<String, Object> original = payload("c1", "d1", "1.0.0", ASSET_SHA);
        ChartEvidence stored = storedEvidence("c1", "d1", "1.0.0", original, ASSET);
        when(evidenceRepo.findByChartIdAndEvidenceDigest("c1", "d1"))
                .thenReturn(Optional.of(stored));

        byte[] otherAsset = "another-png".getBytes(StandardCharsets.UTF_8);
        Map<String, Object> p = payload("c1", "d1", "1.0.0",
                ChartEvidenceService.sha256(otherAsset));

        assertThrows(IllegalStateException.class,
                () -> service.register(body(p, otherAsset)));
        verify(evidenceRepo, never()).save(any(ChartEvidence.class));
    }

    @Test
    @DisplayName("同 digest 内容一致：返回 already_registered，不重复写")
    void sameDigestSameContentIsIdempotent() {
        Map<String, Object> original = payload("c1", "d1", "1.0.0", ASSET_SHA);
        ChartEvidence stored = storedEvidence("c1", "d1", "1.0.0", original, ASSET);
        when(evidenceRepo.findByChartIdAndEvidenceDigest("c1", "d1"))
                .thenReturn(Optional.of(stored));

        Map<String, Object> result = service.register(body(original, ASSET));

        assertEquals("already_registered", result.get("status"));
        assertEquals(ASSET_SHA, result.get("assetSha256"));
        verify(evidenceRepo, never()).save(any(ChartEvidence.class));
    }

    // ---------------------------------------------------------------- 解析

    @Test
    @DisplayName("固定引用：新版本存在时，旧版本仍解析为 ok")
    void oldVersionStaysValidWhenNewerExists() {
        Map<String, Object> oldPayload = payload("c1", "d-old", "1.0.0", ASSET_SHA);
        ChartEvidence oldRow = storedEvidence("c1", "d-old", "1.0.0", oldPayload, ASSET);
        when(evidenceRepo.findByChartIdAndEvidenceDigest("c1", "d-old"))
                .thenReturn(Optional.of(oldRow));

        ChartEvidenceService.Resolved resolved = service.resolve("c1", "d-old");

        assertEquals(ChartEvidenceService.OK, resolved.status);
        assertEquals("1.0.0", resolved.evidence.getEvidenceVersion());
    }

    @Test
    @DisplayName("记录缺失：阻断")
    void missingEvidenceIsBlocked() {
        when(evidenceRepo.findByChartIdAndEvidenceDigest("c1", "nope"))
                .thenReturn(Optional.empty());
        assertEquals(ChartEvidenceService.EVIDENCE_MISSING,
                service.resolve("c1", "nope").status);
    }

    @Test
    @DisplayName("已撤回：阻断")
    void revokedEvidenceIsBlocked() {
        Map<String, Object> p = payload("c1", "d1", "1.0.0", ASSET_SHA);
        ChartEvidence row = storedEvidence("c1", "d1", "1.0.0", p, ASSET);
        row.setStatus(ChartEvidenceService.STATUS_REVOKED);
        when(evidenceRepo.findByChartIdAndEvidenceDigest("c1", "d1"))
                .thenReturn(Optional.of(row));

        assertEquals(ChartEvidenceService.EVIDENCE_REVOKED, service.resolve("c1", "d1").status);
    }

    @Test
    @DisplayName("载荷被改：阻断")
    void tamperedPayloadIsBlocked() {
        Map<String, Object> p = payload("c1", "d1", "1.0.0", ASSET_SHA);
        ChartEvidence row = storedEvidence("c1", "d1", "1.0.0", p, ASSET);
        row.setPayloadJson(row.getPayloadJson() + " ");
        when(evidenceRepo.findByChartIdAndEvidenceDigest("c1", "d1"))
                .thenReturn(Optional.of(row));

        assertEquals(ChartEvidenceService.PAYLOAD_TAMPERED, service.resolve("c1", "d1").status);
    }

    @Test
    @DisplayName("资源被换：阻断")
    void tamperedAssetIsBlocked() {
        Map<String, Object> p = payload("c1", "d1", "1.0.0", ASSET_SHA);
        ChartEvidence row = storedEvidence("c1", "d1", "1.0.0", p, ASSET);
        row.setChartAsset("swapped".getBytes(StandardCharsets.UTF_8));
        when(evidenceRepo.findByChartIdAndEvidenceDigest("c1", "d1"))
                .thenReturn(Optional.of(row));

        assertEquals(ChartEvidenceService.ASSET_MISMATCH, service.resolve("c1", "d1").status);
    }

    // ---------------------------------------------------------------- 附加

    @Test
    @DisplayName("附加引用：版本声明不符 → 拒绝")
    void attachRejectsVersionMismatch() {
        Map<String, Object> p = payload("c1", "d1", "1.0.0", ASSET_SHA);
        ChartEvidence row = storedEvidence("c1", "d1", "1.0.0", p, ASSET);
        when(evidenceRepo.findByChartIdAndEvidenceDigest("c1", "d1"))
                .thenReturn(Optional.of(row));

        IllegalStateException ex = assertThrows(IllegalStateException.class,
                () -> service.attach(1, "c1", "d1", "2.0.0"));
        assertTrue(ex.getMessage().contains("版本不一致"));
        verify(refRepo, never()).save(any(CandidateChartRef.class));
    }

    @Test
    @DisplayName("附加引用：版本一致 → 写入固定 digest")
    void attachStoresFixedDigest() {
        Map<String, Object> p = payload("c1", "d1", "1.0.0", ASSET_SHA);
        ChartEvidence row = storedEvidence("c1", "d1", "1.0.0", p, ASSET);
        when(evidenceRepo.findByChartIdAndEvidenceDigest("c1", "d1"))
                .thenReturn(Optional.of(row));
        when(refRepo.findByCandidateIdAndChartId(1, "c1")).thenReturn(Optional.empty());

        Map<String, Object> result = service.attach(1, "c1", "d1", "1.0.0");

        assertEquals("attached", result.get("status"));
        verify(refRepo).save(any(CandidateChartRef.class));
    }

    @Test
    @DisplayName("附加引用：证据不可用 → 拒绝")
    void attachRejectsWhenEvidenceUnavailable() {
        when(evidenceRepo.findByChartIdAndEvidenceDigest("c1", "gone"))
                .thenReturn(Optional.empty());
        assertThrows(IllegalStateException.class,
                () -> service.attach(1, "c1", "gone", null));
    }

    // ---------------------------------------------------------------- 工具

    private ChartEvidence storedEvidence(String chartId, String digest, String version,
                                         Map<String, Object> payload, byte[] asset) {
        ChartEvidence row = new ChartEvidence();
        row.setChartId(chartId);
        row.setEvidenceDigest(digest);
        row.setEvidenceVersion(version);
        String json;
        try {
            json = new com.fasterxml.jackson.databind.ObjectMapper().writeValueAsString(payload);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
        row.setPayloadJson(json);
        row.setPayloadSha256(ChartEvidenceService.sha256(json.getBytes(StandardCharsets.UTF_8)));
        row.setChartAsset(asset);
        row.setChartAssetSha256(ChartEvidenceService.sha256(asset));
        row.setStatus(ChartEvidenceService.STATUS_ACTIVE);
        row.setCreatedAt("2026-11-02T00:00:00");
        return row;
    }
}
