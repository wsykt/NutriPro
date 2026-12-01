package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.entity.ExerciseRecord;
import com.health.entity.User;
import com.health.service.ExerciseRecordService;
import com.health.service.FamilyRelationService;
import com.health.service.ProfileService;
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
@RequestMapping("/api/exercise")
@CrossOrigin
public class ExerciseRecordController {

    private final ProfileService profileService;
    private final FamilyRelationService familyRelationService;
    private final ExerciseRecordService exerciseRecordService;

    public ExerciseRecordController(ProfileService profileService,
                                    FamilyRelationService familyRelationService,
                                    ExerciseRecordService exerciseRecordService) {
        this.profileService = profileService;
        this.familyRelationService = familyRelationService;
        this.exerciseRecordService = exerciseRecordService;
    }

    private User extractUser(Authentication authentication) {
        return AuthUtil.currentUser(authentication, profileService);
    }

    /**
     * 统一授权判定（docs/203）：拒绝时抛出带原因的异常，由全局处理器映射
     * 401/403/503 + errorCode。
     */
    private int requireOperateUserId(Integer currentUserId, Integer targetUserId, AccessAction action) {
        return AuthUtil.requireOperateUserId(currentUserId, targetUserId, action, familyRelationService);
    }

    /**
     * 旧入口收口（docs/343，照 {@code DietController} 的写法）：{@code targetUserId}
     * 指向他人时一律 403 {@code DELEGATION_REQUIRED}，且在查关系/碰业务之前就拒绝。
     *
     * <p>只用于前端没有调用点、拦下去零功能损失的端点（docs/343 第①批的
     * {@code /stats/today}、{@code /stats/week}）；其余端点仍在被页面调用，本轮不动。</p>
     */
    private int requireSelfOnly(Integer currentUserId, Integer targetUserId, AccessAction action) {
        if (targetUserId != null && !targetUserId.equals(currentUserId)) {
            throw new SubjectAccessDeniedException(AccessDenialReason.LEGACY_TARGET_NOT_SUPPORTED);
        }
        return AuthUtil.requireOperateUserId(currentUserId, targetUserId, action, familyRelationService);
    }

    @PostMapping("/add")
    public ResponseEntity<ApiResponse<ExerciseRecord>> addRecord(
            Authentication authentication,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId,
            @RequestBody Map<String, Object> body) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        int targetId = requireOperateUserId(current.getUserId(), targetUserId, AccessAction.WRITE);

        String exerciseType = body != null ? String.valueOf(body.getOrDefault("exerciseType", "")).trim() : "";
        Integer durationMin = body != null && body.get("durationMin") != null ? Integer.parseInt(String.valueOf(body.get("durationMin"))) : null;
        String note = body != null ? String.valueOf(body.getOrDefault("note", "")).trim() : "";

        if (exerciseType.isEmpty()) {
            return ResponseEntity.badRequest().body(ApiResponse.error(400, "请选择运动类型"));
        }
        if (durationMin == null || durationMin <= 0) {
            return ResponseEntity.badRequest().body(ApiResponse.error(400, "请输入有效的运动时长"));
        }

        ExerciseRecord record = exerciseRecordService.addRecord(targetId, exerciseType, durationMin, note);
        return ResponseEntity.ok(ApiResponse.success("运动记录已添加", record));
    }

    @PostMapping("/add-with-date")
    public ResponseEntity<ApiResponse<ExerciseRecord>> addRecordWithDate(
            Authentication authentication,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId,
            @RequestBody Map<String, Object> body) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        int targetId = requireOperateUserId(current.getUserId(), targetUserId, AccessAction.WRITE);

        String exerciseType = body != null ? String.valueOf(body.getOrDefault("exerciseType", "")).trim() : "";
        Integer durationMin = body != null && body.get("durationMin") != null ? Integer.parseInt(String.valueOf(body.get("durationMin"))) : null;
        String note = body != null ? String.valueOf(body.getOrDefault("note", "")).trim() : "";
        String dateStr = body != null ? String.valueOf(body.getOrDefault("recordDate", "")).trim() : "";

        if (exerciseType.isEmpty()) {
            return ResponseEntity.badRequest().body(ApiResponse.error(400, "请选择运动类型"));
        }
        if (durationMin == null || durationMin <= 0) {
            return ResponseEntity.badRequest().body(ApiResponse.error(400, "请输入有效的运动时长"));
        }

        LocalDate recordDate = dateStr.isEmpty() ? LocalDate.now() : LocalDate.parse(dateStr);
        ExerciseRecord record = exerciseRecordService.addRecordWithDate(targetId, exerciseType, durationMin, note, recordDate);
        return ResponseEntity.ok(ApiResponse.success("运动记录已添加", record));
    }

    @GetMapping("/records")
    public ResponseEntity<ApiResponse<List<ExerciseRecord>>> getRecords(
            Authentication authentication,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        int targetId = requireOperateUserId(current.getUserId(), targetUserId, AccessAction.READ);

        List<ExerciseRecord> records = exerciseRecordService.getRecords(targetId);
        return ResponseEntity.ok(ApiResponse.success(records));
    }

    @GetMapping("/records/today")
    public ResponseEntity<ApiResponse<List<ExerciseRecord>>> getTodayRecords(
            Authentication authentication,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        int targetId = requireOperateUserId(current.getUserId(), targetUserId, AccessAction.READ);

        List<ExerciseRecord> records = exerciseRecordService.getRecordsByDate(targetId, LocalDate.now());
        return ResponseEntity.ok(ApiResponse.success(records));
    }

    @GetMapping("/records/range")
    public ResponseEntity<ApiResponse<List<ExerciseRecord>>> getRecordsByRange(
            Authentication authentication,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId,
            @RequestParam String startDate,
            @RequestParam String endDate) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        int targetId = requireOperateUserId(current.getUserId(), targetUserId, AccessAction.READ);

        List<ExerciseRecord> records = exerciseRecordService.getRecordsByRange(
                targetId, LocalDate.parse(startDate), LocalDate.parse(endDate));
        return ResponseEntity.ok(ApiResponse.success(records));
    }

    @GetMapping("/stats/today")
    public ResponseEntity<ApiResponse<Map<String, Object>>> getTodayStats(
            Authentication authentication,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        int targetId = requireSelfOnly(current.getUserId(), targetUserId, AccessAction.READ);

        Map<String, Object> stats = exerciseRecordService.getTodayStats(targetId);
        return ResponseEntity.ok(ApiResponse.success(stats));
    }

    @GetMapping("/stats/week")
    public ResponseEntity<ApiResponse<Map<String, Object>>> getWeekStats(
            Authentication authentication,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        int targetId = requireSelfOnly(current.getUserId(), targetUserId, AccessAction.READ);

        Map<String, Object> stats = exerciseRecordService.getWeekStats(targetId);
        return ResponseEntity.ok(ApiResponse.success(stats));
    }

    @DeleteMapping("/record/{id}")
    public ResponseEntity<ApiResponse<Void>> deleteRecord(
            Authentication authentication,
            @RequestParam(name = "targetUserId", required = false) Integer targetUserId,
            @PathVariable Integer id) {

        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }

        int targetId = requireOperateUserId(current.getUserId(), targetUserId, AccessAction.DELETE);

        exerciseRecordService.deleteRecord(targetId, id);
        return ResponseEntity.ok(ApiResponse.success("运动记录已删除", null));
    }

    @GetMapping("/types")
    public ResponseEntity<ApiResponse<List<Map<String, Object>>>> getExerciseTypes() {
        List<Map<String, Object>> types = new java.util.ArrayList<>();
        types.add(createExerciseType("跑步", 8.0));
        types.add(createExerciseType("慢跑", 5.0));
        types.add(createExerciseType("游泳", 8.0));
        types.add(createExerciseType("骑行", 6.0));
        types.add(createExerciseType("力量训练", 5.0));
        types.add(createExerciseType("瑜伽", 3.0));
        types.add(createExerciseType("徒步", 4.0));
        types.add(createExerciseType("跳绳", 10.0));
        types.add(createExerciseType("篮球", 7.0));
        types.add(createExerciseType("羽毛球", 5.5));
        types.add(createExerciseType("乒乓球", 4.0));
        types.add(createExerciseType("舞蹈", 4.5));
        types.add(createExerciseType("快走", 3.5));
        types.add(createExerciseType("爬山", 6.0));
        types.add(createExerciseType("太极", 2.5));
        return ResponseEntity.ok(ApiResponse.success(types));
    }

    private Map<String, Object> createExerciseType(String label, double metValue) {
        Map<String, Object> map = new java.util.HashMap<>();
        map.put("label", label);
        map.put("metValue", metValue);
        return map;
    }
}
