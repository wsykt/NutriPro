package com.health.controller;

import com.health.dto.AddMealRequest;
import com.health.dto.ApiResponse;
import com.health.entity.DietMeal;
import com.health.entity.User;
import com.health.service.DietMealWriteService;
import com.health.service.DietService;
import com.health.service.FamilyRelationService;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.*;

import java.util.List;
import java.util.Map;
import com.health.security.AccessAction;
import com.health.security.AccessDenialReason;
import com.health.security.SubjectAccessDeniedException;
import com.health.util.AuthUtil;

@RestController
@RequestMapping("/api/diet")
public class DietController {

    private final DietService dietService;
    private final DietMealWriteService dietMealWriteService;
    private final FamilyRelationService relationService;

    public DietController(DietService dietService,
                          DietMealWriteService dietMealWriteService,
                          FamilyRelationService relationService) {
        this.dietService = dietService;
        this.dietMealWriteService = dietMealWriteService;
        this.relationService = relationService;
    }

    @PostMapping("/add")
    public ResponseEntity<ApiResponse<DietMeal>> addMeal(
            Authentication authentication,
            @RequestBody AddMealRequest request,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {
        User user = extractUser(authentication);
        if (user == null) return unauthorized();
        int operateAs = resolveOperateUserId(user.getUserId(), targetUserId, AccessAction.WRITE);
        DietMeal meal = dietService.addMeal(operateAs, request);
        return ResponseEntity.ok(ApiResponse.success("饮食记录已添加", meal));
    }

    /**
     * 删除一餐。必须带 {@code expectedRevision}（读取时返回的版本号）：
     * 版本不一致返回 409 {@code DIET_MEAL_CHANGED}，不会静默删掉别人的修改。
     * 带 {@code clientToken} 时同一 token 的重复删除只生效一次并回放成功。
     */
    @DeleteMapping("/meal/{mealId}")
    public ResponseEntity<ApiResponse<Object>> deleteMeal(
            Authentication authentication,
            @PathVariable(name = "mealId") Integer mealId,
            @RequestParam(name = "expectedRevision", required = false) Long expectedRevision,
            @RequestParam(name = "clientToken", required = false) String clientToken,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {
        User user = extractUser(authentication);
        if (user == null) return unauthorized();
        int operateAs = resolveOperateUserId(user.getUserId(), targetUserId, AccessAction.DELETE);
        Map<String, Object> deleted = dietMealWriteService.deleteMeal(
                operateAs, mealId, expectedRevision, clientToken);
        if (deleted == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                    .body(ApiResponse.error(HttpStatus.NOT_FOUND.value(), "记录不存在或无权限"));
        }
        // 删除后行已不存在，这里返回的是被删除行删除前的版本号（与修改/读取的 revision 同义）
        return ResponseEntity.ok(ApiResponse.success("已删除", deleted));
    }

    /**
     * 修改一餐（换食物/改份量/改餐次）。整餐替换在同一事务内完成，
     * 校验失败或写库失败都不会留下半条修改。
     *
     * <p>必须带 {@code expectedRevision} 与可选 {@code clientToken}（docs/221）：
     * 版本过期返回 409 {@code DIET_MEAL_CHANGED}；同一 token 重复提交回放首次结果。</p>
     */
    @PutMapping("/meal/{mealId}")
    public ResponseEntity<ApiResponse<Map<String, Object>>> updateMeal(
            Authentication authentication,
            @PathVariable(name = "mealId") Integer mealId,
            @RequestBody AddMealRequest request,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {
        User user = extractUser(authentication);
        if (user == null) return unauthorized();
        int operateAs = resolveOperateUserId(user.getUserId(), targetUserId, AccessAction.UPDATE);
        Map<String, Object> updated = dietMealWriteService.updateMeal(operateAs, mealId, request);
        if (updated == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                    .body(ApiResponse.error(HttpStatus.NOT_FOUND.value(), "记录不存在或无权限"));
        }
        return ResponseEntity.ok(ApiResponse.success("饮食记录已更新", updated));
    }

    /** 单餐营养快照：改/删之后的解释与展示都以这次实算结果为准。 */
    @GetMapping("/meal/{mealId}/analysis")
    public ResponseEntity<ApiResponse<Map<String, Object>>> analyzeMeal(
            Authentication authentication,
            @PathVariable(name = "mealId") Integer mealId,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {
        User user = extractUser(authentication);
        if (user == null) return unauthorized();
        int operateAs = resolveOperateUserId(user.getUserId(), targetUserId, AccessAction.READ);
        Map<String, Object> analysis = dietService.analyzeMeal(operateAs, mealId);
        if (analysis == null) {
            return ResponseEntity.status(HttpStatus.NOT_FOUND)
                    .body(ApiResponse.error(HttpStatus.NOT_FOUND.value(), "记录不存在或无权限"));
        }
        return ResponseEntity.ok(ApiResponse.success(analysis));
    }

    @GetMapping("/date/{date}")
    public ResponseEntity<ApiResponse<List<Map<String, Object>>>> getMealsByDate(
            Authentication authentication,
            @PathVariable(name = "date") String date,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {
        User user = extractUser(authentication);
        if (user == null) return unauthorized();
        int operateAs = resolveOperateUserId(user.getUserId(), targetUserId, AccessAction.READ);
        List<Map<String, Object>> meals = dietService.getMealsByDate(operateAs, date);
        return ResponseEntity.ok(ApiResponse.success(meals));
    }

    @GetMapping("/analyze/{date}")
    public ResponseEntity<ApiResponse<Map<String, Object>>> analyzeDiet(
            Authentication authentication,
            @PathVariable(name = "date") String date,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {
        User user = extractUser(authentication);
        if (user == null) return unauthorized();
        int operateAs = resolveOperateUserId(user.getUserId(), targetUserId, AccessAction.READ);
        Map<String, Object> analysis = dietService.analyzeDiet(operateAs, date);
        return ResponseEntity.ok(ApiResponse.success(analysis));
    }

    /**
     * 统一授权判定（docs/203）：拒绝时抛出带原因的异常，由全局处理器映射
     * 401/403/503 + errorCode，不再统一返回一句"无权"。
     *
     * <p>旧入口收口（docs/308 方案 A）：{@code targetUserId} 指向他人时一律 403
     * {@code DELEGATION_REQUIRED}，且在查关系/碰业务之前就拒绝。代录必须改走
     * {@code /api/delegation/{relationId}}，subject 由服务端从关系推导。
     * 未指定或显式传本人时行为不变，避免误伤本人路径。</p>
     */
    private int resolveOperateUserId(Integer currentUserId, Integer targetUserId, AccessAction action) {
        if (targetUserId != null && !targetUserId.equals(currentUserId)) {
            throw new SubjectAccessDeniedException(
                    AccessDenialReason.LEGACY_TARGET_NOT_SUPPORTED);
        }
        return AuthUtil.requireOperateUserId(currentUserId, targetUserId, action, relationService);
    }

    private User extractUser(Authentication authentication) {
        return AuthUtil.currentUser(authentication);
    }

    private <T> ResponseEntity<ApiResponse<T>> unauthorized() {
        return AuthUtil.unauthorized();
    }
}
