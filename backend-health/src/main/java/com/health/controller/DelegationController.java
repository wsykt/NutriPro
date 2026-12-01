package com.health.controller;

import com.health.dto.AddMealRequest;
import com.health.dto.ApiResponse;
import com.health.dto.DelegationInvitationRequest;
import com.health.entity.DelegationAuditLog;
import com.health.entity.DietMeal;
import com.health.entity.FamilyRelation;
import com.health.entity.User;
import com.health.security.DelegationDeniedException;
import com.health.service.DelegationService;
import com.health.util.AuthUtil;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.*;

import java.time.LocalDate;
import java.time.LocalDateTime;
import java.time.format.DateTimeParseException;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 家属代管入口：只认 relationId，不认请求里的 subject/targetUserId。
 *
 * <p>边界说明：本控制器不修改既有饮食记录接口与饮食建议链，只提供一条
 * 可审计、由服务端推导归属人的代管路径。旧 {@code targetUserId} 入口保持原样，
 * 仍由 {@code SubjectAccessPolicy} 校验关系。</p>
 */
@RestController
@RequestMapping("/api/delegation")
public class DelegationController {

    private final DelegationService delegationService;

    public DelegationController(DelegationService delegationService) {
        this.delegationService = delegationService;
    }

    /** 监护人发起邀请：指定可代管动作与生效期。 */
    @PostMapping("/invitations")
    public ResponseEntity<ApiResponse<FamilyRelation>> invite(Authentication authentication,
                                                              @RequestBody DelegationInvitationRequest request) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null) return AuthUtil.unauthorized();
        if (request == null) {
            throw DelegationDeniedException.invalid("邀请内容不能为空");
        }
        FamilyRelation relation = delegationService.createInvitation(
                user.getUserId(), request.getWardUsername(), request.getScope(),
                parseTime(request.getEffectiveFrom(), "effectiveFrom"),
                parseTime(request.getEffectiveUntil(), "effectiveUntil"));
        return ResponseEntity.ok(ApiResponse.success(relation));
    }

    /** 被监护人确认授权：写入 authorized_at / authorized_by 与审计。 */
    @PostMapping("/{relationId}/confirm")
    public ResponseEntity<ApiResponse<FamilyRelation>> confirm(Authentication authentication,
                                                               @PathVariable Integer relationId) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null) return AuthUtil.unauthorized();
        return ResponseEntity.ok(ApiResponse.success(
                delegationService.confirm(user.getUserId(), relationId)));
    }

    /** 解除/撤销：立即写入撤销时间，后续请求与落库前复查都会失败。 */
    @PostMapping("/{relationId}/revoke")
    public ResponseEntity<ApiResponse<Map<String, Object>>> revoke(Authentication authentication,
                                                                   @PathVariable Integer relationId) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null) return AuthUtil.unauthorized();
        delegationService.revoke(user.getUserId(), relationId);
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("relationId", relationId);
        data.put("status", "rejected");
        return ResponseEntity.ok(ApiResponse.success(data));
    }

    /** 代管上下文读取：返回服务端推导出的 subjectId，不接受前端自报。 */
    @GetMapping("/{relationId}/context")
    public ResponseEntity<ApiResponse<Map<String, Object>>> context(
            Authentication authentication, @PathVariable Integer relationId,
            @RequestHeader(value = "X-Request-Id", required = false) String requestId) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null) return AuthUtil.unauthorized();
        return ResponseEntity.ok(ApiResponse.success(
                delegationService.context(user.getUserId(), relationId, requestId)));
    }

    /** 代管读取饮食记录：subject 由关系推导。 */
    @GetMapping("/{relationId}/diet/{date}")
    public ResponseEntity<ApiResponse<List<Map<String, Object>>>> readDiet(
            Authentication authentication, @PathVariable Integer relationId,
            @PathVariable String date,
            @RequestHeader(value = "X-Request-Id", required = false) String requestId) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null) return AuthUtil.unauthorized();
        validateDate(date);
        return ResponseEntity.ok(ApiResponse.success(
                delegationService.readDiet(user.getUserId(), relationId, date, requestId)));
    }

    /**
     * 代管写入一餐。
     *
     * <p>URL 里没有 subject，请求体里即使带了 targetUserId/subjectId 也不会被读取；
     * 归属人只能来自关系行。</p>
     */
    @PostMapping("/{relationId}/diet/meals")
    public ResponseEntity<ApiResponse<Map<String, Object>>> writeMeal(
            Authentication authentication, @PathVariable Integer relationId,
            @RequestBody AddMealRequest request,
            @RequestHeader(value = "X-Request-Id", required = false) String requestId) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null) return AuthUtil.unauthorized();
        if (request == null) {
            throw DelegationDeniedException.invalid("餐次内容不能为空");
        }
        DietMeal meal = delegationService.writeMeal(user.getUserId(), relationId, request, requestId);
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("mealId", meal == null ? null : meal.getMealId());
        data.put("subjectId", meal == null ? null : meal.getUserId());
        data.put("eatDate", meal == null ? null : meal.getEatDate());
        data.put("mealType", meal == null ? null : meal.getMealType());
        return ResponseEntity.ok(ApiResponse.success(data));
    }

    /** 审计查询：谁以谁的身份做了什么、依据哪条关系。 */
    @GetMapping("/{relationId}/audit")
    public ResponseEntity<ApiResponse<List<DelegationAuditLog>>> audit(
            Authentication authentication, @PathVariable Integer relationId) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null) return AuthUtil.unauthorized();
        return ResponseEntity.ok(ApiResponse.success(
                delegationService.listAudit(user.getUserId(), relationId)));
    }

    private static void validateDate(String date) {
        try {
            LocalDate.parse(date);
        } catch (DateTimeParseException e) {
            throw DelegationDeniedException.invalid("日期格式应为 yyyy-MM-dd");
        }
    }

    private static LocalDateTime parseTime(String raw, String field) {
        if (raw == null || raw.trim().isEmpty()) {
            return null;
        }
        String text = raw.trim();
        try {
            return LocalDateTime.parse(text);
        } catch (DateTimeParseException ignored) {
            try {
                return LocalDate.parse(text).atStartOfDay();
            } catch (DateTimeParseException e) {
                throw DelegationDeniedException.invalid(field + " 格式应为 ISO-8601，如 2026-11-22T00:00:00");
            }
        }
    }
}
