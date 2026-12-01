package com.health.service;

import com.health.entity.NutritionReport;
import com.health.entity.User;
import com.health.repository.NutritionReportRepository;
import com.health.repository.UserRepository;
import com.health.util.nutrition.NutritionAggregation;
import com.health.util.nutrition.NutritionAggregator;
import com.health.util.nutrition.NutritionSnapshot;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.Mock;
import org.mockito.MockitoAnnotations;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.when;

/**
 * 历史报告：服务端重算、逐项快照留档、记录变更后标记 stale 但不改旧值。
 */
@DisplayName("营养报告快照与修改传播")
class NutritionReportServiceTest {

    private static final LocalDate DATE = LocalDate.parse("2026-11-14");

    @Mock
    private NutritionReportRepository reportRepository;
    @Mock
    private UserRepository userRepository;
    @Mock
    private DietService dietService;

    private NutritionReportService service;

    @BeforeEach
    void setUp() {
        MockitoAnnotations.openMocks(this);
        service = new NutritionReportService(reportRepository, userRepository, dietService);
    }

    private User user() {
        User user = new User();
        user.setUserId(1);
        user.setWeight(70.0);
        user.setHeight(175.0);
        user.setAge(30);
        user.setGender("男");
        user.setCrowdType("普通人");
        return user;
    }

    private NutritionSnapshot snapshot(String recordDigest) {
        NutritionAggregation aggregation = NutritionAggregator.aggregate(Collections.emptyList());
        return NutritionSnapshot.of(DATE.toString(), aggregation, recordDigest, Collections.emptyList());
    }

    private Map<String, Object> analysis(double calorie) {
        Map<String, Object> total = new LinkedHashMap<>();
        total.put("calorie", BigDecimal.valueOf(calorie));
        total.put("protein", null);

        Map<String, Object> user = new LinkedHashMap<>();
        user.put("bmr", 1600.0);
        user.put("intakeBmrRatio", 0.8);

        Map<String, Object> status = new LinkedHashMap<>();
        status.put("protein", "unknown");

        Map<String, Object> calculation = new LinkedHashMap<>();
        calculation.put("calc_version", "nc-1.0.0|units-1.0.0|state-1.0.0|food-sha256:food");
        calculation.put("food_data_digest", "sha256:food");

        Map<String, Object> coverage = new LinkedHashMap<>();
        coverage.put("items_total", 0);
        coverage.put("complete", false);
        coverage.put("state", "no_records");

        Map<String, Object> analysis = new LinkedHashMap<>();
        analysis.put("total", total);
        analysis.put("user", user);
        analysis.put("status", status);
        analysis.put("calculation", calculation);
        analysis.put("coverage", coverage);
        return analysis;
    }

    @Test
    @DisplayName("保存报告 - 以服务端重算为准并写入逐项快照")
    void saveReport_UsesServerRecomputeAndStoresSnapshot() {
        when(userRepository.findById(1)).thenReturn(Optional.of(user()));
        when(dietService.analyzeDiet(1, DATE.toString())).thenReturn(analysis(200.0));
        when(dietService.snapshotDay(1, DATE.toString())).thenReturn(snapshot("sha256:records-v1"));
        when(reportRepository.findByUserIdAndReportDate(1, DATE)).thenReturn(Optional.empty());
        when(reportRepository.save(any(NutritionReport.class))).thenAnswer(inv -> inv.getArgument(0));

        Map<String, Object> clientPayload = new LinkedHashMap<>();
        clientPayload.put("reportDate", DATE.toString());
        Map<String, Object> clientTotal = new LinkedHashMap<>();
        clientTotal.put("calorie", 999.0);
        clientPayload.put("total", clientTotal);

        NutritionReport report = service.saveReport(1, clientPayload);

        assertEquals(200.0, report.getTotalCalorie(), 1e-9,
                "客户端/AI 传来的总量不能覆盖服务端重算结果");
        assertNull(report.getTotalProtein(), "未知营养保持 null，不能写成 0");
        assertEquals("sha256:records-v1", report.getRecordDigest());
        assertEquals("current", report.getSnapshotState());
        assertNotNull(report.getSnapshotJson());
        assertTrue(report.getSnapshotJson().contains("record_digest"));
        assertTrue(report.getSnapshotJson().contains("entries"));
        assertEquals(0, new BigDecimal("200.0").compareTo(
                new BigDecimal(String.valueOf(report.getTotalCalorie()))));
    }

    @Test
    @DisplayName("读取报告 - 记录变化后标记 stale，但旧快照数值不漂移")
    void getReportByDate_MarksStaleButKeepsArchivedValues() {
        NutritionReport archived = new NutritionReport();
        archived.setUserId(1);
        archived.setReportDate(DATE);
        archived.setTotalCalorie(100.0);
        archived.setRecordDigest("sha256:records-v1");

        when(reportRepository.findByUserIdAndReportDate(1, DATE)).thenReturn(Optional.of(archived));
        when(dietService.snapshotDay(1, DATE.toString())).thenReturn(snapshot("sha256:records-v2"));

        NutritionReport report = service.getReportByDate(1, DATE).orElseThrow(AssertionError::new);

        assertEquals("stale", report.getSnapshotState());
        assertEquals("sha256:records-v2", report.getCurrentRecordDigest());
        assertEquals(100.0, report.getTotalCalorie(), 1e-9,
                "修改记录后旧报告仍保留当时的数值，不随当前记录漂移");
    }

    @Test
    @DisplayName("读取报告 - 记录摘要一致时为 current")
    void getReportByDate_CurrentWhenDigestMatches() {
        NutritionReport archived = new NutritionReport();
        archived.setTotalCalorie(100.0);
        archived.setRecordDigest("sha256:records-v1");

        when(reportRepository.findByUserIdAndReportDate(1, DATE)).thenReturn(Optional.of(archived));
        when(dietService.snapshotDay(1, DATE.toString())).thenReturn(snapshot("sha256:records-v1"));

        assertEquals("current", service.getReportByDate(1, DATE).get().getSnapshotState());
    }

    @Test
    @DisplayName("读取报告 - 旧版本没有记录摘要时标 unverifiable，不假装最新")
    void getReportByDate_UnverifiableWithoutDigest() {
        NutritionReport legacy = new NutritionReport();
        legacy.setTotalCalorie(100.0);

        when(reportRepository.findByUserIdAndReportDate(1, DATE)).thenReturn(Optional.of(legacy));
        when(dietService.snapshotDay(1, DATE.toString())).thenReturn(snapshot("sha256:records-v1"));

        assertEquals("unverifiable", service.getReportByDate(1, DATE).get().getSnapshotState());
    }
}
