package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.dto.FoodDTO;
import com.health.entity.Food;
import com.health.repository.FoodRepository;
import com.health.service.FoodService;
import com.health.util.ErrorResponses;
import org.springframework.http.ResponseEntity;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.*;

import java.util.List;
import java.util.Map;
import java.util.Set;

@RestController
@RequestMapping("/api/food")
public class FoodController {

    private final FoodService foodService;
    private final com.health.service.AiChatClientService aiChatClient;
    private final FoodRepository foodRepository;

    public FoodController(FoodService foodService,
                          com.health.service.AiChatClientService aiChatClient,
                          FoodRepository foodRepository) {
        this.foodService = foodService;
        this.aiChatClient = aiChatClient;
        this.foodRepository = foodRepository;
    }

    /**
     * 让 AI 推荐「每100克食物对比图」的候选食物（docs/143）。
     *
     * <p>只给建议，不替人做决定：返回候选列表，管理员点选后才进入图表。
     * 之所以要 ADMIN：每次调用都是一次模型开销，不该对外开放。</p>
     *
     * <p>返回里的 `items[].nutrients` **全部来自食物库**，模型只贡献"挑哪些、为什么"。</p>
     */
    @PostMapping("/chart-suggest")
    @PreAuthorize("hasRole('ADMIN')")
    public ResponseEntity<ApiResponse<Map<String, Object>>> chartSuggest(@RequestBody Map<String, Object> body) {
        Object rawTopic = body == null ? null : body.get("topic");
        String topic = rawTopic == null ? "" : String.valueOf(rawTopic).trim();
        if (topic.isEmpty() || topic.length() > 80)
            throw com.health.util.BusinessException.invalidPayload("topic 必填且不超过80字");
        Object rawPersona = body.get("persona");
        String persona = rawPersona == null ? "" : String.valueOf(rawPersona).trim();
        int limit = 8;
        Object rawLimit = body.get("limit");
        if (rawLimit instanceof Number) limit = ((Number) rawLimit).intValue();
        limit = Math.max(1, Math.min(limit, 12));
        return ResponseEntity.ok(ApiResponse.success(aiChatClient.suggestChartFoods(topic, persona, limit)));
    }

    @GetMapping("/catalog")
    public ResponseEntity<ApiResponse<Map<String, Object>>> catalog(
            @RequestParam(name = "keyword", defaultValue = "") String keyword, @RequestParam(name = "category", defaultValue = "") String category,
            @RequestParam(name = "page", defaultValue = "0") int page, @RequestParam(name = "size", defaultValue = "24") int size) {
        return ResponseEntity.ok(ApiResponse.success(foodService.browseCatalog(keyword, category, page, size)));
    }

    @GetMapping("/catalog/{foodId}")
    public ResponseEntity<ApiResponse<Map<String, Object>>> catalogDetail(@PathVariable(name = "foodId") Integer foodId) {
        return ResponseEntity.ok(ApiResponse.success(foodService.catalogDetail(foodId)));
    }

    @GetMapping("/search")
    public ResponseEntity<ApiResponse<List<FoodDTO>>> searchFoods(@RequestParam(name = "keyword", required = false) String keyword) {
        List<FoodDTO> foods = foodService.searchFoods(keyword);
        return ResponseEntity.ok(ApiResponse.success(foods));
    }

    @GetMapping("/list")
    public ResponseEntity<ApiResponse<List<FoodDTO>>> getAllFoods() {
        List<FoodDTO> foods = foodService.getAllApprovedFoods();
        return ResponseEntity.ok(ApiResponse.success(foods));
    }

    @GetMapping("/category/{category}")
    public ResponseEntity<ApiResponse<List<FoodDTO>>> getFoodsByCategory(@PathVariable(name = "category") String category) {
        List<FoodDTO> foods = foodService.getFoodsByCategory(category);
        return ResponseEntity.ok(ApiResponse.success(foods));
    }

    @GetMapping("/{foodId}")
    public ResponseEntity<ApiResponse<FoodDTO>> getFoodById(@PathVariable(name = "foodId") Integer foodId) {
        FoodDTO food = foodService.getFoodById(foodId);
        if (food == null) {
            return ResponseEntity.badRequest().body(ApiResponse.error("食物不存在"));
        }
        return ResponseEntity.ok(ApiResponse.success(food));
    }

    /**
     * 精确名热量查询（docs/333 CAL）：
     * 只接受已通过口径审核的目标记录，不做子串匹配，不落默认值。
     * 未命中/未审核/生熟不符/同名歧义时 available=false。
     */
    @GetMapping("/calorie-lookup")
    public ResponseEntity<ApiResponse<Map<String, Object>>> calorieLookup(
            @RequestParam(name = "name") String name,
            @RequestParam(name = "state", defaultValue = "") String state) {
        String target = name == null ? "" : name.trim().replace("（", "(").replace("）", ")");
        Map<String, Object> out = new java.util.LinkedHashMap<>();
        out.put("name", target);
        if (target.isEmpty()) {
            out.put("available", false);
            out.put("reason", "empty_name");
            return ResponseEntity.ok(ApiResponse.success(out));
        }
        List<Food> rows = foodRepository.findByNameExact(target);
        rows = rows.stream()
                .filter(f -> "confirmed".equalsIgnoreCase(f.getBasisReviewStatus()))
                .collect(java.util.stream.Collectors.toList());
        if (rows.isEmpty()) {
            out.put("available", false);
            out.put("reason", "not_found_or_basis_pending");
            return ResponseEntity.ok(ApiResponse.success(out));
        }
        if (state != null && !state.trim().isEmpty()) {
            String want = state.trim().toLowerCase();
            rows = rows.stream()
                    .filter(f -> want.equalsIgnoreCase(f.getFoodState()))
                    .collect(java.util.stream.Collectors.toList());
            if (rows.isEmpty()) {
                out.put("available", false);
                out.put("reason", "state_mismatch");
                return ResponseEntity.ok(ApiResponse.success(out));
            }
        }
        java.util.Set<java.math.BigDecimal> values = rows.stream()
                .map(Food::getCalorie).filter(java.util.Objects::nonNull)
                .collect(java.util.stream.Collectors.toSet());
        if (values.isEmpty()) {
            out.put("available", false);
            out.put("reason", "calorie_missing");
            return ResponseEntity.ok(ApiResponse.success(out));
        }
        if (values.size() > 1) {
            out.put("available", false);
            out.put("reason", "ambiguous");
            return ResponseEntity.ok(ApiResponse.success(out));
        }
        Food best = rows.get(0);
        out.put("available", true);
        out.put("reason", "ok");
        out.put("kcal_per_100g", best.getCalorie());
        out.put("matched_food_id", best.getFoodId());
        out.put("matched_name", best.getFoodName());
        out.put("food_state", best.getFoodState());
        out.put("basis_review_status", best.getBasisReviewStatus());
        return ResponseEntity.ok(ApiResponse.success(out));
    }

    @PostMapping("/batch-lookup")
    public ResponseEntity<ApiResponse<Map<String, FoodDTO>>> batchLookup(@RequestBody Map<String, List<String>> request) {
        List<String> names = request.getOrDefault("names", new java.util.ArrayList<>());
        Map<String, FoodDTO> result = foodService.batchLookup(names);
        return ResponseEntity.ok(ApiResponse.success(result));
    }

    @PostMapping("/add")
    public ResponseEntity<ApiResponse<Food>> addFood(@RequestBody Food food) {
        Food saved = foodService.addFood(food);
        return ResponseEntity.ok(ApiResponse.success("食物已提交，等待管理员审核", saved));
    }

    @GetMapping("/pending")
    @PreAuthorize("hasRole('ADMIN')")
    public ResponseEntity<ApiResponse<List<FoodDTO>>> getPendingFoods() {
        List<FoodDTO> foods = foodService.getPendingFoods();
        return ResponseEntity.ok(ApiResponse.success(foods));
    }

    @PostMapping("/approve/{foodId}")
    @PreAuthorize("hasRole('ADMIN')")
    public ResponseEntity<ApiResponse<Food>> approveFood(@PathVariable(name = "foodId") Integer foodId) {
        try {
            Food approved = foodService.approveFood(foodId);
            return ResponseEntity.ok(ApiResponse.success("食物已审核通过", approved));
        } catch (Exception e) {
            return ErrorResponses.of("审核通过食物", e);
        }
    }

    @PostMapping("/reject/{foodId}")
    @PreAuthorize("hasRole('ADMIN')")
    public ResponseEntity<ApiResponse<Food>> rejectFood(@PathVariable(name = "foodId") Integer foodId) {
        try {
            Food rejected = foodService.rejectFood(foodId);
            return ResponseEntity.ok(ApiResponse.success("食物已拒绝", rejected));
        } catch (Exception e) {
            return ErrorResponses.of("拒绝食物", e);
        }
    }
}
