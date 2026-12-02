package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.dto.FoodBasisReviewRequest;
import com.health.entity.Article;
import com.health.entity.ArticleAnalysis;
import com.health.entity.ExerciseRecord;
import com.health.entity.FamilyRelation;
import com.health.entity.Food;
import com.health.entity.FoodBasisAudit;
import com.health.entity.Recipe;
import com.health.entity.User;
import com.health.service.ArticleAnalysisService;
import com.health.service.ArticleCandidateService;
import com.health.service.ArticleService;
import com.health.service.DietService;
import com.health.service.ExerciseRecordService;
import com.health.service.FamilyRelationService;
import com.health.service.FoodBasisReviewService;
import com.health.service.FoodService;
import com.health.repository.FoodBasisAuditRepository;
import com.health.repository.FoodRepository;
import com.health.service.ProfileService;
import com.health.service.RecipeService;
import com.health.util.AuthUtil;
import com.health.util.BusinessException;
import com.health.util.ErrorCode;
import com.health.util.ErrorResponses;
import lombok.extern.slf4j.Slf4j;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.*;

import java.util.*;
import java.util.stream.Collectors;

@Slf4j
@RestController
@RequestMapping("/api/admin")
@PreAuthorize("hasRole('ADMIN')")
public class AdminController {

    private final ProfileService profileService;
    private final FoodService foodService;
    private final FoodBasisReviewService foodBasisReviewService;
    private final FoodBasisAuditRepository foodBasisAuditRepository;
    private final FoodRepository foodRepository;
    private final FamilyRelationService relationService;
    private final ExerciseRecordService exerciseRecordService;
    private final RecipeService recipeService;
    private final ArticleService articleService;
    private final ArticleAnalysisService articleAnalysisService;
    private final ArticleCandidateService articleCandidateService;
    private final DietService dietService;

    public AdminController(ProfileService profileService, FoodService foodService,
                           FoodBasisReviewService foodBasisReviewService,
                           FoodBasisAuditRepository foodBasisAuditRepository,
                           FoodRepository foodRepository,
                           FamilyRelationService relationService,
                           ExerciseRecordService exerciseRecordService, RecipeService recipeService,
                           ArticleService articleService, ArticleAnalysisService articleAnalysisService,
                           ArticleCandidateService articleCandidateService,
                           DietService dietService) {
        this.profileService = profileService;
        this.foodService = foodService;
        this.foodBasisReviewService = foodBasisReviewService;
        this.foodBasisAuditRepository = foodBasisAuditRepository;
        this.foodRepository = foodRepository;
        this.relationService = relationService;
        this.exerciseRecordService = exerciseRecordService;
        this.recipeService = recipeService;
        this.articleService = articleService;
        this.articleAnalysisService = articleAnalysisService;
        this.articleCandidateService = articleCandidateService;
        this.dietService = dietService;
    }

    @GetMapping("/users")
    public ResponseEntity<ApiResponse<List<Map<String, Object>>>> getAllUsers() {
        List<User> users = profileService.getAllUsers();
        // 脱敏：不返回 password 哈希，仅返回业务字段
        List<Map<String, Object>> result = users.stream().map(u -> {
            Map<String, Object> map = new LinkedHashMap<>();
            map.put("userId", u.getUserId());
            map.put("username", u.getUsername());
            map.put("gender", u.getGender());
            map.put("height", u.getHeight());
            map.put("weight", u.getWeight());
            map.put("age", u.getAge());
            map.put("crowdType", u.getCrowdType());
            map.put("role", u.getRole());
            map.put("createdAt", u.getCreatedAt() != null ? u.getCreatedAt().toString() : null);
            map.put("allergicFoods", u.getAllergicFoods());
            map.put("dietaryRestrictions", u.getDietaryRestrictions());
            map.put("tastePreference", u.getTastePreference());
            map.put("elderlyMode", u.getElderlyMode());
            return map;
        }).collect(Collectors.toList());
        return ResponseEntity.ok(ApiResponse.success(result));
    }

    @GetMapping("/users-with-relations")
    public ResponseEntity<ApiResponse<List<Map<String, Object>>>> getAllUsersWithRelations() {
        List<User> users = profileService.getAllUsers();
        List<Map<String, Object>> result = users.stream().map(u -> {
            Map<String, Object> map = new LinkedHashMap<>();
            map.put("userId", u.getUserId());
            map.put("username", u.getUsername());
            map.put("crowdType", u.getCrowdType());
            map.put("role", u.getRole());
            map.put("age", u.getAge());
            map.put("gender", u.getGender());

            List<FamilyRelation> myWards = relationService.getMyWards(u.getUserId());
            List<FamilyRelation> myGuardians = relationService.getMyGuardians(u.getUserId());

            List<String> wardNames = myWards.stream()
                .map(r -> r.getWardUsername() != null ? r.getWardUsername() : "id-" + r.getWardId())
                .collect(Collectors.toList());
            List<String> guardianNames = myGuardians.stream()
                .map(r -> r.getGuardianUsername() != null ? r.getGuardianUsername() : "id-" + r.getGuardianId())
                .collect(Collectors.toList());

            map.put("wards", wardNames);
            map.put("guardians", guardianNames);
            return map;
        }).collect(Collectors.toList());
        return ResponseEntity.ok(ApiResponse.success(result));
    }

    @GetMapping("/users/{userId}")
    public ResponseEntity<ApiResponse<Map<String, Object>>> getUserDetail(@PathVariable Integer userId) {
        Map<String, Object> info = profileService.getUserInfo(userId);
        if (info == null) {
            return ResponseEntity.badRequest().body(ApiResponse.error(400, "用户不存在"));
        }
        return ResponseEntity.ok(ApiResponse.success(info));
    }

    /**
     * 流程演示专用：用户详情（身份 + 身高体重 + 近两日饮食记录 + 近 5 条运动记录）。
     * 供管理员在「AI 流程演示」点【详情】查看 test 账号的完整演示数据。
     */
    @GetMapping("/flow/user-detail/{userId}")
    public ResponseEntity<ApiResponse<Map<String, Object>>> getFlowUserDetail(@PathVariable Integer userId) {
        Map<String, Object> info = profileService.getUserInfo(userId);
        if (info == null) {
            return ResponseEntity.badRequest().body(ApiResponse.error(400, "用户不存在"));
        }

        // 近两日饮食记录（按日期去重，最多取两个不同日期）
        List<String> recentDates = dietService.getRecentDietDates(userId, 2);
        List<Map<String, Object>> diet = new ArrayList<>();
        for (String date : recentDates) {
            diet.addAll(dietService.getMealsByDate(userId, date));
        }
        info.put("diet", diet);

        // 近 5 条运动记录（仅已审核通过的）
        List<ExerciseRecord> records = exerciseRecordService.getRecords(userId);
        List<Map<String, Object>> exercise = new ArrayList<>();
        int limit = Math.min(5, records.size());
        for (int i = 0; i < limit; i++) {
            ExerciseRecord r = records.get(i);
            Map<String, Object> m = new HashMap<>();
            m.put("id", r.getId());
            m.put("exerciseType", r.getExerciseType());
            m.put("durationMin", r.getDurationMin());
            m.put("caloriesBurned", r.getCaloriesBurned());
            m.put("recordDate", r.getRecordDate() != null ? r.getRecordDate().toString() : null);
            m.put("note", r.getNote());
            m.put("status", r.getStatus());
            exercise.add(m);
        }
        info.put("exercise", exercise);

        return ResponseEntity.ok(ApiResponse.success(info));
    }

    @DeleteMapping("/users/{userId}")
    public ResponseEntity<ApiResponse<String>> deleteUser(@PathVariable Integer userId) {
        try {
            Map<String, Object> info = profileService.getUserInfo(userId);
            if (info == null) {
                return ResponseEntity.badRequest().body(ApiResponse.error(400, "用户不存在"));
            }
            if ("admin".equals(info.get("role"))) {
                return ResponseEntity.badRequest().body(ApiResponse.error(400, "不能删除管理员账号"));
            }
            profileService.deleteUser(userId);
            return ResponseEntity.ok(ApiResponse.success("用户已删除", "deleted"));
        } catch (Exception e) {
            // 不回显 e.getMessage()：异常文案可能含 SQL/堆栈细节，直接返给客户端属于信息泄漏；
            // 固定对外文案 + log.error 留痕排障。
            log.error("删除用户失败: userId={}", userId, e);
            return ResponseEntity.badRequest().body(ApiResponse.error(400, "删除用户失败，请稍后重试"));
        }
    }

    @GetMapping("/food/list")
    public ResponseEntity<ApiResponse<List<Food>>> getAllFoods() {
        List<Food> foods = foodService.getAllFoods();
        return ResponseEntity.ok(ApiResponse.success(foods));
    }

    @PutMapping("/food/update/{foodId}")
    public ResponseEntity<ApiResponse<Food>> updateFood(@PathVariable Integer foodId, @RequestBody Food updated,
                                                        Authentication authentication) {
        try {
            User actor = AuthUtil.currentUser(authentication);
            Food food = foodService.updateFood(foodId, updated,
                    actor == null ? null : actor.getUserId(), AuthUtil.username(authentication));
            return ResponseEntity.ok(ApiResponse.success("食物已更新", food));
        } catch (Exception e) {
            return ErrorResponses.of("更新食物", e);
        }
    }

    @DeleteMapping("/food/{foodId}")
    public ResponseEntity<ApiResponse<String>> deleteFood(@PathVariable Integer foodId) {
        try {
            foodService.deleteFood(foodId);
            return ResponseEntity.ok(ApiResponse.success("食物已删除", "deleted"));
        } catch (Exception e) {
            return ErrorResponses.of("删除食物", e);
        }
    }

    @PostMapping("/food/approve/{foodId}")
    public ResponseEntity<ApiResponse<Food>> approveFood(@PathVariable Integer foodId) {
        try {
            Food approved = foodService.approveFood(foodId);
            return ResponseEntity.ok(ApiResponse.success("食物已审核通过", approved));
        } catch (Exception e) {
            return ErrorResponses.of("审核通过食物", e);
        }
    }

    @PostMapping("/food/reject/{foodId}")
    public ResponseEntity<ApiResponse<Food>> rejectFood(@PathVariable Integer foodId) {
        try {
            Food rejected = foodService.rejectFood(foodId);
            return ResponseEntity.ok(ApiResponse.success("食物已拒绝", rejected));
        } catch (Exception e) {
            return ErrorResponses.of("拒绝食物", e);
        }
    }

    /**
     * 食物口径审核：确认 / 撤回（docs/354 A、docs/355）。
     *
     * <p>与 {@code approve/reject} 的区别：那两个改的是<b>公开发布状态</b>
     * （{@code status}），本接口改的是<b>数值图表能不能用</b>
     * （{@code basis_review_status}）。两者刻意不混。</p>
     *
     * <p>操作者只从认证上下文取，请求体里的 {@code operator/reviewedBy} 一概不读
     * —— 审批不能替他人签字。状态迁移用 CAS，并发被改返回
     * {@link ErrorCode#FOOD_BASIS_STATE_CONFLICT}；状态与审计同事务，
     * 审计写失败整笔回滚（{@link ErrorCode#FOOD_BASIS_AUDIT_FAILED}）。</p>
     */
    @PostMapping("/food/{foodId}/basis-review")
    public ResponseEntity<ApiResponse<Map<String, Object>>> reviewBasis(
            @PathVariable Integer foodId,
            @RequestBody FoodBasisReviewRequest request,
            Authentication authentication) {
        String operator = AuthUtil.username(authentication);
        if (operator == null) throw BusinessException.unauthorized("缺少审核身份");
        User actor = AuthUtil.currentUser(authentication);
        Integer operatorId = actor == null ? null : actor.getUserId();
        String action = request == null || request.action == null ? "" : request.action.trim().toLowerCase();
        Food food;
        if ("confirm".equals(action)) {
            food = foodBasisReviewService.confirm(foodId, request, operatorId, operator, null);
        } else if ("retract".equals(action)) {
            food = foodBasisReviewService.retract(foodId, request, operatorId, operator, null);
        } else {
            throw new BusinessException(HttpStatus.BAD_REQUEST, ErrorCode.INVALID_CANDIDATE_PAYLOAD,
                    "action 只能是 confirm 或 retract");
        }
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("foodId", food.getFoodId());
        result.put("foodName", food.getFoodName());
        result.put("basisReviewStatus", food.getBasisReviewStatus());
        result.put("sourceVersion", food.getSourceVersion());
        result.put("foodState", food.getFoodState());
        result.put("preparationMethod", food.getPreparationMethod());
        result.put("basisMassG", food.getBasisMassG());
        result.put("edibleBasis", food.getEdibleBasis());
        result.put("operator", operator);
        return ResponseEntity.ok(ApiResponse.success(
                "confirm".equals(action) ? "食物口径已确认" : "食物口径已撤回", result));
    }

    /**
     * 食物口径审核事件（只读，docs/355 §1.3）。
     *
     * <p>管理端要能回答"谁在什么时候、基于哪一版来源、把状态从什么改成什么、为什么"。
     * 审计表只追加，本接口不改任何状态；{@code evidenceJson} 原样返回，便于复核
     * 数值范围、生熟/可食部口径与操作者留痕。</p>
     */
    @GetMapping("/food/{foodId}/basis-audit")
    public ResponseEntity<ApiResponse<Map<String, Object>>> basisAudit(@PathVariable Integer foodId) {
        Food food = foodRepository.findById(foodId).orElse(null);
        if (food == null) {
            throw BusinessException.notFound("食物不存在");
        }
        List<FoodBasisAudit> audits = foodBasisAuditRepository.findByFoodIdOrderByAuditIdAsc(foodId);
        List<Map<String, Object>> items = new ArrayList<>();
        for (FoodBasisAudit a : audits) {
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("auditId", a.getAuditId());
            row.put("action", a.getAction());
            row.put("fromStatus", a.getFromStatus());
            row.put("toStatus", a.getToStatus());
            row.put("reason", a.getReason());
            row.put("evidenceVersion", a.getEvidenceVersion());
            row.put("evidenceLocator", a.getEvidenceLocator());
            row.put("evidenceJson", a.getEvidenceJson());
            row.put("operatorId", a.getOperatorId());
            row.put("operatorName", a.getOperatorName());
            row.put("requestId", a.getRequestId());
            row.put("createdAt", a.getCreatedAt());
            items.add(row);
        }
        Map<String, Object> current = new LinkedHashMap<>();
        current.put("foodId", food.getFoodId());
        current.put("foodName", food.getFoodName());
        current.put("basisReviewStatus", food.getBasisReviewStatus());
        current.put("sourceVersion", food.getSourceVersion());
        current.put("foodState", food.getFoodState());
        current.put("preparationMethod", food.getPreparationMethod());
        current.put("basisMassG", food.getBasisMassG());
        current.put("edibleBasis", food.getEdibleBasis());
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("current", current);
        result.put("count", items.size());
        result.put("items", items);
        return ResponseEntity.ok(ApiResponse.success(result));
    }

    @GetMapping("/stats/crowd-type")
    public ResponseEntity<ApiResponse<Map<String, Object>>> getCrowdTypeStats() {
        List<User> users = profileService.getAllUsers();
        Map<String, Long> counts = users.stream()
            .filter(u -> u.getRole() == null || !"admin".equals(u.getRole()))
            .collect(Collectors.groupingBy(u -> {
                String ct = u.getCrowdType();
                return (ct == null || ct.trim().isEmpty()) ? "未设置" : ct;
            }, Collectors.counting()));

        List<Map<String, Object>> list = new ArrayList<>();
        for (Map.Entry<String, Long> entry : counts.entrySet()) {
            Map<String, Object> item = new LinkedHashMap<>();
            item.put("name", entry.getKey());
            item.put("value", entry.getValue().intValue());
            list.add(item);
        }
        list.sort((a, b) -> Integer.compare((Integer) b.get("value"), (Integer) a.get("value")));

        Map<String, Object> result = new LinkedHashMap<>();
        result.put("total", users.size());
        result.put("data", list);
        return ResponseEntity.ok(ApiResponse.success(result));
    }

    // ===================== 运动记录管理 =====================
    @GetMapping("/exercise-records")
    public ResponseEntity<ApiResponse<List<ExerciseRecord>>> getAllExerciseRecords() {
        List<ExerciseRecord> records = exerciseRecordService.getAllRecords();
        return ResponseEntity.ok(ApiResponse.success(records));
    }

    @GetMapping("/exercise-records/status/{status}")
    public ResponseEntity<ApiResponse<List<ExerciseRecord>>> getExerciseRecordsByStatus(@PathVariable String status) {
        List<ExerciseRecord> records = exerciseRecordService.getRecordsByStatus(status);
        return ResponseEntity.ok(ApiResponse.success(records));
    }

    @PostMapping("/exercise-records/approve/{recordId}")
    public ResponseEntity<ApiResponse<ExerciseRecord>> approveExerciseRecord(@PathVariable Integer recordId) {
        ExerciseRecord record = exerciseRecordService.approveRecord(recordId);
        if (record == null) {
            return ResponseEntity.notFound().build();
        }
        return ResponseEntity.ok(ApiResponse.success("已审核通过", record));
    }

    @PostMapping("/exercise-records/reject/{recordId}")
    public ResponseEntity<ApiResponse<ExerciseRecord>> rejectExerciseRecord(@PathVariable Integer recordId) {
        ExerciseRecord record = exerciseRecordService.rejectRecord(recordId);
        if (record == null) {
            return ResponseEntity.notFound().build();
        }
        return ResponseEntity.ok(ApiResponse.success("已拒绝", record));
    }

    @DeleteMapping("/exercise-records/{recordId}")
    public ResponseEntity<ApiResponse<String>> deleteExerciseRecord(@PathVariable Integer recordId) {
        exerciseRecordService.deleteRecordById(recordId);
        return ResponseEntity.ok(ApiResponse.success("已删除", "deleted"));
    }

    // ===================== 食谱库管理 =====================
    @GetMapping("/recipes")
    public ResponseEntity<ApiResponse<List<Recipe>>> getAllRecipes() {
        List<Recipe> recipes = recipeService.getAllRecipes();
        return ResponseEntity.ok(ApiResponse.success(recipes));
    }

    @GetMapping("/recipes/{recipeId}")
    public ResponseEntity<ApiResponse<Recipe>> getRecipeById(@PathVariable Integer recipeId) {
        Recipe recipe = recipeService.getRecipeById(recipeId);
        if (recipe == null) {
            return ResponseEntity.notFound().build();
        }
        return ResponseEntity.ok(ApiResponse.success(recipe));
    }

    @PostMapping("/recipes")
    public ResponseEntity<ApiResponse<Recipe>> createRecipe(@RequestBody Map<String, Object> recipeData) {
        Recipe recipe = recipeService.saveRecipe(0, recipeData);
        return ResponseEntity.ok(ApiResponse.success("创建成功", recipe));
    }

    @PutMapping("/recipes/{recipeId}")
    public ResponseEntity<ApiResponse<Recipe>> updateRecipe(@PathVariable Integer recipeId, @RequestBody Map<String, Object> recipeData) {
        Recipe recipe = recipeService.updateRecipe(recipeId, recipeData);
        if (recipe == null) {
            return ResponseEntity.notFound().build();
        }
        return ResponseEntity.ok(ApiResponse.success("更新成功", recipe));
    }

    @DeleteMapping("/recipes/{recipeId}")
    public ResponseEntity<ApiResponse<String>> deleteRecipe(@PathVariable Integer recipeId) {
        recipeService.deleteRecipe(recipeId);
        return ResponseEntity.ok(ApiResponse.success("已删除", "deleted"));
    }

    // ===================== 文章管理（含AI质量分析） =====================

    /** 获取所有文章（含质量评分） */
    @GetMapping("/articles")
    public ResponseEntity<ApiResponse<List<Article>>> getAllArticles() {
        List<Article> articles = articleService.getAllArticlesForAdmin();
        return ResponseEntity.ok(ApiResponse.success(articles));
    }

    /** 获取单篇文章详情 */
    @GetMapping("/articles/{id}")
    public ResponseEntity<ApiResponse<Article>> getArticleDetail(@PathVariable Integer id) {
        Article article = articleService.getArticleByIdDirect(id);
        if (article == null) {
            return ResponseEntity.notFound().build();
        }
        return ResponseEntity.ok(ApiResponse.success(article));
    }

    /** 更新文章 */
    @PutMapping("/articles/{id}")
    public ResponseEntity<ApiResponse<Article>> updateArticle(@PathVariable Integer id, @RequestBody Article article) {
        Article updated = articleService.updateArticle(id, article);
        if (updated == null) {
            return ResponseEntity.notFound().build();
        }
        return ResponseEntity.ok(ApiResponse.success("文章已更新", updated));
    }

    /** 删除文章 */
    @DeleteMapping("/articles/{id}")
    public ResponseEntity<ApiResponse<String>> deleteArticle(@PathVariable Integer id) {
        articleService.deleteArticle(id);
        return ResponseEntity.ok(ApiResponse.success("文章已删除", "deleted"));
    }

    /** 执行AI文章质量分析 */
    @PostMapping("/articles/{id}/analyze")
    public ResponseEntity<ApiResponse<ArticleAnalysis>> analyzeArticle(@PathVariable Integer id) {
        ArticleAnalysis analysis = articleAnalysisService.analyzeArticle(id);
        if (analysis == null) {
            return ResponseEntity.notFound().build();
        }
        return ResponseEntity.ok(ApiResponse.success("分析完成", analysis));
    }

    /** 批量分析所有文章 */
    @PostMapping("/articles/analyze-all")
    public ResponseEntity<ApiResponse<Map<String, Object>>> analyzeAllArticles() {
        int count = articleAnalysisService.analyzeAllArticles();
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("analyzedCount", count);
        return ResponseEntity.ok(ApiResponse.success("已分析 " + count + " 篇文章", result));
    }

    /** 获取文章的最新分析记录 */
    @GetMapping("/articles/{id}/analysis")
    public ResponseEntity<ApiResponse<ArticleAnalysis>> getLatestAnalysis(@PathVariable Integer id) {
        ArticleAnalysis analysis = articleAnalysisService.getLatestAnalysis(id);
        if (analysis == null) {
            return ResponseEntity.ok(ApiResponse.success(null));
        }
        return ResponseEntity.ok(ApiResponse.success(analysis));
    }

    /** 获取文章的所有分析历史 */
    @GetMapping("/articles/{id}/analysis-history")
    public ResponseEntity<ApiResponse<List<ArticleAnalysis>>> getAnalysisHistory(@PathVariable Integer id) {
        List<ArticleAnalysis> history = articleAnalysisService.getAnalysisHistory(id);
        return ResponseEntity.ok(ApiResponse.success(history));
    }

    /** 获取低质量文章列表 */
    @GetMapping("/articles/low-quality")
    public ResponseEntity<ApiResponse<List<Map<String, Object>>>> getLowQualityArticles(
            @RequestParam(defaultValue = "60") int threshold) {
        List<Map<String, Object>> articles = articleAnalysisService.getLowQualityArticles(threshold);
        return ResponseEntity.ok(ApiResponse.success(articles));
    }

    /** 获取分析统计数据 */
    @GetMapping("/articles/analysis-stats")
    public ResponseEntity<ApiResponse<Map<String, Object>>> getAnalysisStats() {
        Map<String, Object> stats = articleAnalysisService.getAnalysisStats();
        return ResponseEntity.ok(ApiResponse.success(stats));
    }

    /** 应用优化建议 */
    @PostMapping("/articles/analysis/{id}/apply")
    public ResponseEntity<ApiResponse<ArticleAnalysis>> applyOptimization(@PathVariable Long id) {
        ArticleAnalysis analysis = articleAnalysisService.applyOptimization(id);
        if (analysis == null) {
            return ResponseEntity.notFound().build();
        }
        return ResponseEntity.ok(ApiResponse.success("优化建议已应用", analysis));
    }

    /**
     * 已发布文章的来源待复核清单（docs/350）。
     *
     * <p>哪些已发布文章的候选引用了<b>非 confirmed</b> 的食物（撤回 / 驳回 / 状态为空 /
     * 取值无法判定 / 记录已删）。<b>只读</b>：不自动下架、不改任何状态 —— 一条食物撤回
     * 可能牵动多篇文章，自动下架的误伤面比"人工复核"大得多。</p>
     */
    @GetMapping("/articles/source-review")
    public ResponseEntity<ApiResponse<Map<String, Object>>> articleSourceReview() {
        return ResponseEntity.ok(ApiResponse.success(articleCandidateService.publishedSourcesNeedingReview()));
    }
}

