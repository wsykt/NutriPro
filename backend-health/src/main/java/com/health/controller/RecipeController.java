package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.entity.Recipe;
import com.health.entity.RecipeIngredient;
import com.health.service.RecipeService;
import com.health.service.FamilyRelationService;
import com.health.entity.User;
import com.health.security.AccessAction;
import com.health.util.AuthUtil;
import org.springframework.security.core.Authentication;
import org.springframework.http.HttpStatus;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.ResponseEntity;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.*;

import java.util.List;
import java.util.Map;

@RestController
@RequestMapping("/api/recipes")
public class RecipeController {
    /** JSON whole numbers deserialize as Integer, not Double. */
    static java.math.BigDecimal parseAmount(Object value) {
        if (!(value instanceof Number)) throw new IllegalArgumentException("食材数量必须是正数");
        java.math.BigDecimal amount = new java.math.BigDecimal(value.toString());
        if (amount.signum() <= 0 || amount.compareTo(new java.math.BigDecimal("100000")) > 0)
            throw new IllegalArgumentException("食材数量超出有效范围");
        return amount;
    }

    @Autowired
    private RecipeService recipeService;

    @Autowired
    private FamilyRelationService familyRelationService;

    /** 统一授权判定（docs/203），拒绝时抛出带原因的异常由全局处理器映射。 */
    private int requireOperateUserId(Integer currentUserId, Integer subjectId, AccessAction action) {
        return AuthUtil.requireOperateUserId(currentUserId, subjectId, action, familyRelationService);
    }

    @GetMapping
    public ResponseEntity<ApiResponse<List<Map<String, Object>>>> searchRecipes(
            @RequestParam(name = "keyword", required = false) String keyword) {
        List<Map<String, Object>> recipes = recipeService.searchRecipesWithIngredients(keyword);
        return ResponseEntity.ok(ApiResponse.success(recipes));
    }

    @GetMapping("/{recipeId}")
    public ResponseEntity<ApiResponse<Recipe>> getRecipeById(@PathVariable Integer recipeId) {
        Recipe recipe = recipeService.getRecipeById(recipeId);
        if (recipe == null) {
            return ResponseEntity.ok(ApiResponse.error("菜谱不存在"));
        }
        return ResponseEntity.ok(ApiResponse.success(recipe));
    }

    @GetMapping("/{recipeId}/ingredients")
    public ResponseEntity<ApiResponse<List<RecipeIngredient>>> getIngredients(
            @PathVariable Integer recipeId) {
        List<RecipeIngredient> ingredients = recipeService.getIngredientsByRecipeId(recipeId);
        return ResponseEntity.ok(ApiResponse.success(ingredients));
    }

    @GetMapping("/{recipeId}/detail")
    public ResponseEntity<ApiResponse<Map<String, Object>>> getRecipeDetail(
            @PathVariable Integer recipeId,
            @RequestParam(name = "userId", required = false) Integer userId,
            Authentication authentication) {
        if (userId != null) {
            User current = AuthUtil.currentUser(authentication);
            if (authentication == null || !authentication.isAuthenticated() || current == null)
                throw new ResponseStatusException(HttpStatus.UNAUTHORIZED, "个性化菜谱需要登录");
            requireOperateUserId(current.getUserId(), userId, AccessAction.READ);
        }
        Map<String, Object> result = recipeService.getRecipeWithSubstitution(recipeId, userId);
        if (result.isEmpty()) {
            return ResponseEntity.ok(ApiResponse.error("菜谱不存在"));
        }
        return ResponseEntity.ok(ApiResponse.success(result));
    }

    @PostMapping
    @PreAuthorize("hasRole('ADMIN')")
    public ResponseEntity<ApiResponse<Recipe>> createRecipe(
            @RequestBody Map<String, Object> body) {
        Recipe recipe = new Recipe();
        recipe.setRecipeName((String) body.get("recipeName"));
        recipe.setDescription((String) body.get("description"));
        recipe.setTags((String) body.get("tags"));
        
        @SuppressWarnings("unchecked")
        List<Map<String, Object>> ingredientMaps = (List<Map<String, Object>>) body.get("ingredients");
        List<RecipeIngredient> ingredients = new java.util.ArrayList<RecipeIngredient>();
        for (Map<String, Object> map : ingredientMaps) {
            RecipeIngredient ingredient = new RecipeIngredient();
            ingredient.setIngredientName((String) map.get("ingredientName"));
            ingredient.setAmount(parseAmount(map.get("amount")));
            ingredient.setUnit((String) map.get("unit"));
            ingredients.add(ingredient);
        }
        
        Recipe saved = recipeService.createRecipe(recipe, ingredients);
        return ResponseEntity.ok(ApiResponse.success(saved));
    }

    @PutMapping("/{recipeId}")
    @PreAuthorize("hasRole('ADMIN')")
    public ResponseEntity<ApiResponse<Recipe>> updateRecipe(
            @PathVariable Integer recipeId,
            @RequestBody Map<String, Object> body) {
        Recipe recipe = new Recipe();
        recipe.setRecipeName((String) body.get("recipeName"));
        recipe.setDescription((String) body.get("description"));
        recipe.setTags((String) body.get("tags"));
        
        @SuppressWarnings("unchecked")
        List<Map<String, Object>> ingredientMaps = (List<Map<String, Object>>) body.get("ingredients");
        List<RecipeIngredient> ingredients = new java.util.ArrayList<RecipeIngredient>();
        for (Map<String, Object> map : ingredientMaps) {
            RecipeIngredient ingredient = new RecipeIngredient();
            ingredient.setIngredientName((String) map.get("ingredientName"));
            ingredient.setAmount(parseAmount(map.get("amount")));
            ingredient.setUnit((String) map.get("unit"));
            ingredients.add(ingredient);
        }
        
        Recipe updated = recipeService.updateRecipe(recipeId, recipe, ingredients);
        if (updated == null) {
            return ResponseEntity.ok(ApiResponse.error("菜谱不存在"));
        }
        return ResponseEntity.ok(ApiResponse.success(updated));
    }

    @DeleteMapping("/{recipeId}")
    @PreAuthorize("hasRole('ADMIN')")
    public ResponseEntity<ApiResponse<Void>> deleteRecipe(@PathVariable Integer recipeId) {
        recipeService.deleteRecipe(recipeId);
        return ResponseEntity.ok(ApiResponse.success(null));
    }
}
