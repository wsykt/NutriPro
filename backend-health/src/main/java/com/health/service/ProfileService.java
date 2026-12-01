package com.health.service;

import com.health.dto.RegisterRequest;
import com.health.entity.BodyMetricsHistory;
import com.health.entity.DietMeal;
import com.health.entity.User;
import com.health.repository.AiConversationRecordRepository;
import com.health.repository.BodyMetricsHistoryRepository;
import com.health.repository.DietItemRepository;
import com.health.repository.DietMealRepository;
import com.health.repository.ExerciseRecordRepository;
import com.health.repository.FamilyRelationRepository;
import com.health.repository.NutritionReportRepository;
import com.health.repository.SavedRecipeRepository;
import com.health.repository.ShareTokenRepository;
import com.health.repository.UserRepository;
import com.health.util.NutritionCalculator;
import com.health.vo.UserProfileVO;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import lombok.extern.slf4j.Slf4j;

import java.time.LocalDate;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

@Slf4j
@Service
public class ProfileService {

    private final UserRepository userRepository;
    private final PasswordEncoder passwordEncoder;
    private final BodyMetricsHistoryRepository historyRepository;
    private final FamilyRelationRepository familyRelationRepo;
    private final DietMealRepository dietMealRepository;
    private final DietItemRepository dietItemRepository;
    private final ExerciseRecordRepository exerciseRecordRepository;
    private final SavedRecipeRepository savedRecipeRepository;
    private final NutritionReportRepository nutritionReportRepository;
    private final ShareTokenRepository shareTokenRepository;
    private final AiConversationRecordRepository aiConversationRecordRepository;

    public ProfileService(UserRepository userRepository, PasswordEncoder passwordEncoder,
                          BodyMetricsHistoryRepository historyRepository,
                          FamilyRelationRepository familyRelationRepo,
                          DietMealRepository dietMealRepository,
                          DietItemRepository dietItemRepository,
                          ExerciseRecordRepository exerciseRecordRepository,
                          SavedRecipeRepository savedRecipeRepository,
                          NutritionReportRepository nutritionReportRepository,
                          ShareTokenRepository shareTokenRepository,
                          AiConversationRecordRepository aiConversationRecordRepository) {
        this.userRepository = userRepository;
        this.passwordEncoder = passwordEncoder;
        this.historyRepository = historyRepository;
        this.familyRelationRepo = familyRelationRepo;
        this.dietMealRepository = dietMealRepository;
        this.dietItemRepository = dietItemRepository;
        this.exerciseRecordRepository = exerciseRecordRepository;
        this.savedRecipeRepository = savedRecipeRepository;
        this.nutritionReportRepository = nutritionReportRepository;
        this.shareTokenRepository = shareTokenRepository;
        this.aiConversationRecordRepository = aiConversationRecordRepository;
    }

    public User getProfile(Integer userId) {
        return userRepository.findById(userId).orElse(null);
    }

    /** 按用户名查用户（Controller 层提取当前登录用户用），不存在返回 null。 */
    public User findByUsername(String username) {
        if (username == null || username.trim().isEmpty()) return null;
        return userRepository.findByUsername(username).orElse(null);
    }

    /**
     * 更新用户资料，并把今天的身高/体重/年龄/BMR 快照到身体指标历史表。
     * 返回值 Map 中包含 updatedUser 和 snapshotHistory。
     */
    @Transactional
    public Map<String, Object> updateProfileWithSnapshot(Integer userId, RegisterRequest request) {
        log.info("开始更新用户资料, userId={}", userId);
        User user = userRepository.findById(userId).orElseThrow(() -> new RuntimeException("用户不存在"));

        if (request.getGender() != null) user.setGender(request.getGender());
        if (request.getHeight() != null) user.setHeight(request.getHeight());
        if (request.getWeight() != null) user.setWeight(request.getWeight());
        if (request.getAge() != null) user.setAge(request.getAge());
        // 白名单校验（与 DB CHECK 同源）：空白视为"未提供"不予覆盖，非法值 400 明确报错
        String crowdType = com.health.util.CrowdTypes.normalize(request.getCrowdType());
        if (crowdType != null) user.setCrowdType(crowdType);

        user = userRepository.save(user);

        // 快照到历史表，同一天如果已经有就覆盖
        String today = LocalDate.now().format(DateTimeFormatter.ISO_LOCAL_DATE);
        Optional<BodyMetricsHistory> existing = historyRepository.findByUserIdAndRecordDate(userId, today);
        BodyMetricsHistory history = existing.orElse(new BodyMetricsHistory());
        history.setUserId(userId);
        history.setRecordDate(today);
        history.setHeight(user.getHeight());
        history.setWeight(user.getWeight());
        history.setAge(user.getAge());
        history.setCrowdType(user.getCrowdType());
        history.setBmr(NutritionCalculator.calculateBMR(user.getWeight(), user.getHeight(), user.getAge(), user.getGender()));
        history = historyRepository.save(history);

        Map<String, Object> result = new HashMap<>();
        result.put("user", user);
        result.put("snapshot", history);
        log.info("用户资料更新完成, userId={}", userId);
        return result;
    }

    public List<User> getAllUsers() {
        return userRepository.findAll();
    }

    public Map<String, Object> getUserInfo(Integer userId) {
        User user = getProfile(userId);
        if (user == null) return null;

        Map<String, Object> info = new HashMap<>();
        info.put("userId", user.getUserId());
        info.put("username", user.getUsername());
        info.put("gender", user.getGender());
        info.put("height", user.getHeight());
        info.put("weight", user.getWeight());
        info.put("age", user.getAge());
        info.put("crowdType", user.getCrowdType());
        info.put("role", user.getRole());
        info.put("createdAt", user.getCreatedAt() != null ? user.getCreatedAt().toString() : null);
        info.put("allergicFoods", user.getAllergicFoods());
        info.put("dietaryRestrictions", user.getDietaryRestrictions());
        info.put("tastePreference", user.getTastePreference());
        info.put("elderlyMode", user.getElderlyMode());

        double bmr = NutritionCalculator.calculateBMR(user.getWeight(), user.getHeight(), user.getAge(), user.getGender());
        info.put("bmr", bmr);

        double bmi = NutritionCalculator.calculateBMI(user.getWeight(), user.getHeight());
        info.put("bmi", bmi);
        info.put("bmiStatus", NutritionCalculator.getBMIStatus(bmi));

        return info;
    }

    public UserProfileVO getUserProfileVO(Integer userId) {
        User user = getProfile(userId);
        return UserProfileVO.fromEntity(user);
    }

    @Transactional
    public User updateDietaryProfile(Integer userId, Map<String, Object> dietaryProfile) {
        User user = userRepository.findById(userId).orElseThrow(() -> new RuntimeException("用户不存在"));
        
        if (dietaryProfile.containsKey("allergicFoods")) {
            user.setAllergicFoods((String) dietaryProfile.get("allergicFoods"));
        }
        if (dietaryProfile.containsKey("dietaryRestrictions")) {
            user.setDietaryRestrictions((String) dietaryProfile.get("dietaryRestrictions"));
        }
        if (dietaryProfile.containsKey("tastePreference")) {
            user.setTastePreference((String) dietaryProfile.get("tastePreference"));
        }
        if (dietaryProfile.containsKey("elderlyMode")) {
            user.setElderlyMode((Integer) dietaryProfile.get("elderlyMode"));
        }
        
        return userRepository.save(user);
    }

    /**
     * 删除用户及其全部关联数据（按依赖序清理子表，杜绝孤儿数据）。
     *
     * <p>背景：原实现只删 body_metrics_history 与 family_relation，
     * diet_meal/diet_item、exercise_record、saved_recipe、nutrition_report、
     * share_token、ai_conversation_record 全部残留成孤儿数据；其中
     * <b>share_token 残留意味着别人仍可凭令牌查看"已删除用户"的健康数据</b>，
     * 属于隐私合规风险，因此 share_token 按 owner/subject 两个方向清理。</p>
     *
     * <p>diet_item 没有 user_id 字段（经 meal_id 归属 diet_meal），
     * 因此先查该用户的餐食 ID，再按餐食批量删条目，最后删餐食。</p>
     */
    @Transactional
    public void deleteUser(Integer userId) {
        // ① 饮食记录：diet_item → diet_meal
        List<DietMeal> meals = dietMealRepository.findByUserIdOrderByEatDateDesc(userId);
        if (!meals.isEmpty()) {
            List<Integer> mealIds = new ArrayList<>();
            for (DietMeal meal : meals) {
                mealIds.add(meal.getMealId());
            }
            int itemsDeleted = dietItemRepository.deleteByMealIdIn(mealIds);
            if (itemsDeleted > 0) {
                log.info("已删除 {} 条饮食条目记录, userId={}", itemsDeleted, userId);
            }
        }
        int mealsDeleted = dietMealRepository.deleteByUserId(userId);
        if (mealsDeleted > 0) {
            log.info("已删除 {} 条餐食记录, userId={}", mealsDeleted, userId);
        }

        // ② 运动记录
        int exerciseDeleted = exerciseRecordRepository.deleteByUserId(userId);
        if (exerciseDeleted > 0) {
            log.info("已删除 {} 条运动记录, userId={}", exerciseDeleted, userId);
        }

        // ③ 收藏食谱
        int recipesDeleted = savedRecipeRepository.deleteByUserId(userId);
        if (recipesDeleted > 0) {
            log.info("已删除 {} 条收藏食谱, userId={}", recipesDeleted, userId);
        }

        // ④ 营养报告
        int reportsDeleted = nutritionReportRepository.deleteByUserId(userId);
        if (reportsDeleted > 0) {
            log.info("已删除 {} 条营养报告, userId={}", reportsDeleted, userId);
        }

        // ⑤ 分享令牌：owner 与 subject 两个方向都要删，防止已删用户数据仍可被查看
        shareTokenRepository.deleteByOwnerUserId(userId);
        shareTokenRepository.deleteBySubjectUserId(userId);
        log.info("已撤销该用户相关分享令牌, userId={}", userId);

        // ⑥ AI 对话记录
        int conversationsDeleted = aiConversationRecordRepository.deleteByUserId(userId);
        if (conversationsDeleted > 0) {
            log.info("已删除 {} 条 AI 对话记录, userId={}", conversationsDeleted, userId);
        }

        // ⑦ 身体指标历史
        int metricsDeleted = historyRepository.deleteByUserId(userId);
        if (metricsDeleted > 0) {
            log.info("已删除 {} 条身体指标历史记录", metricsDeleted);
        }

        // ⑧ 亲属关系（作为监护人和作为被监护人）
        familyRelationRepo.deleteByGuardianId(userId);
        familyRelationRepo.deleteByWardId(userId);

        // ⑨ 最后删除用户
        userRepository.deleteById(userId);
    }


}
