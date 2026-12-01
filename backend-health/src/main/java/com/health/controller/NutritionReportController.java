package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.entity.NutritionReport;
import com.health.entity.User;
import com.health.service.BodyMetricsHistoryService;
import com.health.service.FamilyRelationService;
import com.health.service.NutritionReportService;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.*;

import java.time.LocalDate;
import java.util.List;
import java.util.Map;
import com.health.security.AccessAction;
import com.health.security.AccessDenialReason;
import com.health.security.SubjectAccessDeniedException;
import com.health.util.AuthUtil;

@RestController
@RequestMapping("/api/report")
public class NutritionReportController {

    private final NutritionReportService reportService;
    private final FamilyRelationService relationService;
    private final BodyMetricsHistoryService metricsService;

    public NutritionReportController(NutritionReportService reportService,
                                      FamilyRelationService relationService,
                                      BodyMetricsHistoryService metricsService) {
        this.reportService = reportService;
        this.relationService = relationService;
        this.metricsService = metricsService;
    }

    @PostMapping("/save")
    public ResponseEntity<ApiResponse<NutritionReport>> saveReport(
            Authentication authentication,
            @RequestBody Map<String, Object> request,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {
        User user = extractUser(authentication);
        if (user == null) return unauthorized();
        int operateAs = requireSelfOnly(user.getUserId(), targetUserId, AccessAction.WRITE);
        NutritionReport report = reportService.saveReport(operateAs, request);
        try {
            metricsService.snapshotFromUser(operateAs, report.getReportDate());
        } catch (Exception ignore) {
        }
        return ResponseEntity.ok(ApiResponse.success("报告已保存", report));
    }

    @GetMapping("/date/{date}")
    public ResponseEntity<ApiResponse<NutritionReport>> getReportByDate(
            Authentication authentication,
            @PathVariable(name = "date") String date,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {
        User user = extractUser(authentication);
        if (user == null) return unauthorized();
        int operateAs = requireSelfOnly(user.getUserId(), targetUserId, AccessAction.READ);
        NutritionReport report = reportService.getReportByDate(operateAs, LocalDate.parse(date))
                .orElse(null);
        return ResponseEntity.ok(ApiResponse.success(report));
    }

    @GetMapping("/list")
    public ResponseEntity<ApiResponse<List<NutritionReport>>> getUserReports(
            Authentication authentication,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {
        User user = extractUser(authentication);
        if (user == null) return unauthorized();
        int operateAs = requireOperateUserId(user.getUserId(), targetUserId, AccessAction.READ);
        List<NutritionReport> reports = reportService.getUserReports(operateAs);
        return ResponseEntity.ok(ApiResponse.success(reports));
    }

    @GetMapping("/range")
    public ResponseEntity<ApiResponse<List<NutritionReport>>> getReportsBetween(
            Authentication authentication,
            @RequestParam(name = "startDate") String startDate,
            @RequestParam(name = "endDate") String endDate,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {
        User user = extractUser(authentication);
        if (user == null) return unauthorized();
        int operateAs = requireSelfOnly(user.getUserId(), targetUserId, AccessAction.READ);
        List<NutritionReport> reports = reportService.getUserReportsBetween(
                operateAs, LocalDate.parse(startDate), LocalDate.parse(endDate));
        return ResponseEntity.ok(ApiResponse.success(reports));
    }

    @DeleteMapping("/{reportId}")
    public ResponseEntity<ApiResponse<Void>> deleteReport(
            Authentication authentication,
            @PathVariable(name = "reportId") Integer reportId,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {
        User user = extractUser(authentication);
        if (user == null) return unauthorized();
        int operateAs = requireSelfOnly(user.getUserId(), targetUserId, AccessAction.DELETE);
        reportService.deleteReport(reportId, operateAs);
        return ResponseEntity.ok(ApiResponse.success("报告已删除", null));
    }

    /** 统一授权判定（docs/203），拒绝时抛出带原因的异常由全局处理器映射。 */
    private int requireOperateUserId(Integer currentUserId, Integer targetUserId, AccessAction action) {
        return AuthUtil.requireOperateUserId(currentUserId, targetUserId, action, relationService);
    }

    /**
     * 旧入口收口（docs/343，照 {@code DietController} 的写法）：{@code targetUserId}
     * 指向他人时一律 403 {@code DELEGATION_REQUIRED}，且在查关系/碰业务之前就拒绝。
     *
     * <p>只用于前端没有调用点、拦下去零功能损失的端点（docs/343 第①批）；
     * {@code /list} 仍走 {@link #requireOperateUserId}，因为首页与功能中心在调它。</p>
     */
    private int requireSelfOnly(Integer currentUserId, Integer targetUserId, AccessAction action) {
        if (targetUserId != null && !targetUserId.equals(currentUserId)) {
            throw new SubjectAccessDeniedException(AccessDenialReason.LEGACY_TARGET_NOT_SUPPORTED);
        }
        return AuthUtil.requireOperateUserId(currentUserId, targetUserId, action, relationService);
    }

    private User extractUser(Authentication authentication) {
        return AuthUtil.currentUser(authentication);
    }

    private <T> ResponseEntity<ApiResponse<T>> unauthorized() {
        return AuthUtil.unauthorized();
    }

    private <T> ResponseEntity<ApiResponse<T>> forbidden(String msg) {
        return AuthUtil.forbidden(msg);
    }
}
