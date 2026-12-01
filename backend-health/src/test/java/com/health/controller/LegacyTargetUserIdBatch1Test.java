package com.health.controller;

import com.health.config.GlobalExceptionHandler;
import com.health.entity.NutritionReport;
import com.health.entity.User;
import com.health.service.BodyMetricsHistoryService;
import com.health.service.ExerciseRecordService;
import com.health.service.FamilyRelationService;
import com.health.service.NutritionReportService;
import com.health.service.ProfileService;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.http.MediaType;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.Authentication;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.request.MockHttpServletRequestBuilder;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.time.LocalDate;
import java.util.Optional;

import static org.hamcrest.Matchers.containsString;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.delete;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

/**
 * 旧入口收口·第①批（docs/343，方案同 docs/308 方案 A 的 {@code DietController}）。
 *
 * <p>本批只覆盖前端零调用点的 6 个端点：{@code /api/report/{save,date,range,{id}}}
 * 与 {@code /api/exercise/stats/{today,week}}。它们带他人的 {@code targetUserId}
 * 时必须 403 {@code DELEGATION_REQUIRED}，且**在查关系、碰业务之前**就拒绝——
 * 拦在入口但已经写库等于没拦。</p>
 *
 * <p>同时验证三件容易被"多拦"破坏的事：显式传本人、不传、以及仍在被页面调用的
 * {@code /api/report/list} 与 {@code /api/exercise/records} 行为不变。</p>
 */
@DisplayName("旧入口收口第①批：report 4 个 + exercise stats 2 个")
class LegacyTargetUserIdBatch1Test {

    private static final String REPORT_SAVE_BODY = "{\"reportDate\":\"2026-12-01\"}";

    private NutritionReportService reportService;
    private FamilyRelationService relationService;
    private BodyMetricsHistoryService metricsService;
    private ProfileService profileService;
    private ExerciseRecordService exerciseRecordService;
    private MockMvc reportMvc;
    private MockMvc exerciseMvc;

    @BeforeEach
    void setUp() {
        reportService = mock(NutritionReportService.class);
        relationService = mock(FamilyRelationService.class);
        metricsService = mock(BodyMetricsHistoryService.class);
        profileService = mock(ProfileService.class);
        exerciseRecordService = mock(ExerciseRecordService.class);

        reportMvc = MockMvcBuilders.standaloneSetup(
                        new NutritionReportController(reportService, relationService, metricsService))
                .setControllerAdvice(new GlobalExceptionHandler())
                .build();
        exerciseMvc = MockMvcBuilders.standaloneSetup(
                        new ExerciseRecordController(profileService, relationService, exerciseRecordService))
                .setControllerAdvice(new GlobalExceptionHandler())
                .build();

        NutritionReport report = new NutritionReport();
        report.setReportDate(LocalDate.parse("2026-12-01"));
        when(reportService.saveReport(any(), any())).thenReturn(report);
        when(reportService.getReportByDate(any(), any())).thenReturn(Optional.of(report));
    }

    // ---- 1. 带他人的 targetUserId：403 DELEGATION_REQUIRED，业务层与关系层零调用 ----

    @Test
    @DisplayName("report 4 个端点：403 DELEGATION_REQUIRED，报告/指标/关系层零调用")
    void reportEndpointsRejectForeignTarget() throws Exception {
        // 前提：旧的布尔判定本会放行。收口后这个桩不应被查询。
        when(relationService.isConfirmedGuardian(7, 9)).thenReturn(true);

        MockHttpServletRequestBuilder[] requests = {
                post("/api/report/save").contentType(MediaType.APPLICATION_JSON).content(REPORT_SAVE_BODY),
                get("/api/report/date/2026-12-01"),
                get("/api/report/range").param("startDate", "2026-12-01").param("endDate", "2026-12-07"),
                delete("/api/report/100")
        };

        for (MockHttpServletRequestBuilder request : requests) {
            reportMvc.perform(request.principal(auth(7)).param("targetUserId", "9"))
                    .andExpect(status().isForbidden())
                    .andExpect(jsonPath("$.code").value(403))
                    .andExpect(jsonPath("$.errorCode").value("DELEGATION_REQUIRED"))
                    .andExpect(jsonPath("$.message").value(containsString("/api/delegation")));
        }

        // save 的指标快照副作用也必须在拦截前就断掉
        verifyNoInteractions(reportService, metricsService, relationService);
    }

    @Test
    @DisplayName("exercise stats 2 个端点：403 DELEGATION_REQUIRED，运动/关系层零调用")
    void exerciseStatsEndpointsRejectForeignTarget() throws Exception {
        when(relationService.isConfirmedGuardian(7, 9)).thenReturn(true);

        MockHttpServletRequestBuilder[] requests = {
                get("/api/exercise/stats/today"),
                get("/api/exercise/stats/week")
        };

        for (MockHttpServletRequestBuilder request : requests) {
            exerciseMvc.perform(request.principal(auth(7)).param("targetUserId", "9"))
                    .andExpect(status().isForbidden())
                    .andExpect(jsonPath("$.code").value(403))
                    .andExpect(jsonPath("$.errorCode").value("DELEGATION_REQUIRED"))
                    .andExpect(jsonPath("$.message").value(containsString("/api/delegation")));
        }

        verifyNoInteractions(exerciseRecordService, relationService);
    }

    // ---- 2. 本人路径不受影响 ----

    @Test
    @DisplayName("显式传本人 targetUserId：6 个端点仍 200，且不查关系")
    void explicitSelfTargetStaysOk() throws Exception {
        MockHttpServletRequestBuilder[] reportRequests = {
                post("/api/report/save").contentType(MediaType.APPLICATION_JSON).content(REPORT_SAVE_BODY),
                get("/api/report/date/2026-12-01"),
                get("/api/report/range").param("startDate", "2026-12-01").param("endDate", "2026-12-07"),
                delete("/api/report/100")
        };
        for (MockHttpServletRequestBuilder request : reportRequests) {
            reportMvc.perform(request.principal(auth(7)).param("targetUserId", "7"))
                    .andExpect(status().isOk());
        }

        MockHttpServletRequestBuilder[] exerciseRequests = {
                get("/api/exercise/stats/today"),
                get("/api/exercise/stats/week")
        };
        for (MockHttpServletRequestBuilder request : exerciseRequests) {
            exerciseMvc.perform(request.principal(auth(7)).param("targetUserId", "7"))
                    .andExpect(status().isOk());
        }

        verify(reportService).saveReport(eq(7), any());
        verify(exerciseRecordService).getTodayStats(7);
        verify(exerciseRecordService).getWeekStats(7);
        // 本人路径由 policy 直接放行，不查关系
        verifyNoInteractions(relationService);
    }

    @Test
    @DisplayName("不传 targetUserId：6 个端点仍 200，且不查关系")
    void absentTargetStaysOk() throws Exception {
        MockHttpServletRequestBuilder[] reportRequests = {
                post("/api/report/save").contentType(MediaType.APPLICATION_JSON).content(REPORT_SAVE_BODY),
                get("/api/report/date/2026-12-01"),
                get("/api/report/range").param("startDate", "2026-12-01").param("endDate", "2026-12-07"),
                delete("/api/report/100")
        };
        for (MockHttpServletRequestBuilder request : reportRequests) {
            reportMvc.perform(request.principal(auth(7))).andExpect(status().isOk());
        }

        MockHttpServletRequestBuilder[] exerciseRequests = {
                get("/api/exercise/stats/today"),
                get("/api/exercise/stats/week")
        };
        for (MockHttpServletRequestBuilder request : exerciseRequests) {
            exerciseMvc.perform(request.principal(auth(7))).andExpect(status().isOk());
        }

        verify(reportService).saveReport(eq(7), any());
        verify(exerciseRecordService).getTodayStats(7);
        verify(exerciseRecordService).getWeekStats(7);
        verifyNoInteractions(relationService);
    }

    // ---- 3. 不要多拦：仍在被页面调用的端点行为不变 ----

    @Test
    @DisplayName("未收口端点不被误拦：/api/report/list 与 /api/exercise/records 仍按旧代录口径放行")
    void unrelatedEndpointsAreNotOverBlocked() throws Exception {
        when(relationService.isConfirmedGuardian(7, 9)).thenReturn(true);

        reportMvc.perform(get("/api/report/list").principal(auth(7)).param("targetUserId", "9"))
                .andExpect(status().isOk());
        exerciseMvc.perform(get("/api/exercise/records").principal(auth(7)).param("targetUserId", "9"))
                .andExpect(status().isOk());

        verify(reportService).getUserReports(9);
        verify(exerciseRecordService).getRecords(9);
    }

    private static Authentication auth(int userId) {
        User user = new User();
        user.setUserId(userId);
        user.setUsername("user-" + userId);
        return new UsernamePasswordAuthenticationToken(user, null);
    }
}
