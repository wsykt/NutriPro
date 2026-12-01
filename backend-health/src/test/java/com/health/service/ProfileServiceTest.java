package com.health.service;

import com.health.entity.DietMeal;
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
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.InOrder;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.MockitoAnnotations;
import org.springframework.security.crypto.password.PasswordEncoder;

import java.util.Collections;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/**
 * ProfileService 单元测试
 * 覆盖删号（deleteUser）的级联清理：各关联表数据清零、分享令牌撤销、子表先于用户表删除
 */
@DisplayName("用户资料服务测试")
class ProfileServiceTest {

    @Mock
    private UserRepository userRepository;
    @Mock
    private PasswordEncoder passwordEncoder;
    @Mock
    private BodyMetricsHistoryRepository historyRepository;
    @Mock
    private FamilyRelationRepository familyRelationRepo;
    @Mock
    private DietMealRepository dietMealRepository;
    @Mock
    private DietItemRepository dietItemRepository;
    @Mock
    private ExerciseRecordRepository exerciseRecordRepository;
    @Mock
    private SavedRecipeRepository savedRecipeRepository;
    @Mock
    private NutritionReportRepository nutritionReportRepository;
    @Mock
    private ShareTokenRepository shareTokenRepository;
    @Mock
    private AiConversationRecordRepository aiConversationRecordRepository;

    @InjectMocks
    private ProfileService profileService;

    @BeforeEach
    void setUp() {
        MockitoAnnotations.openMocks(this);
    }

    private DietMeal createMeal(Integer mealId, Integer userId) {
        DietMeal meal = new DietMeal();
        meal.setMealId(mealId);
        meal.setUserId(userId);
        meal.setEatDate("2026-10-18");
        meal.setMealType("lunch");
        return meal;
    }

    @Test
    @DisplayName("删号应级联清理该用户全部关联表数据")
    void deleteUser_应级联删除各表该用户数据() {
        Integer userId = 42;
        when(dietMealRepository.findByUserIdOrderByEatDateDesc(userId))
                .thenReturn(Collections.singletonList(createMeal(77, userId)));
        when(dietItemRepository.deleteByMealIdIn(anyList())).thenReturn(2);
        when(dietMealRepository.deleteByUserId(userId)).thenReturn(1);
        when(exerciseRecordRepository.deleteByUserId(userId)).thenReturn(1);
        when(savedRecipeRepository.deleteByUserId(userId)).thenReturn(1);
        when(nutritionReportRepository.deleteByUserId(userId)).thenReturn(1);
        when(aiConversationRecordRepository.deleteByUserId(userId)).thenReturn(1);
        when(historyRepository.deleteByUserId(userId)).thenReturn(1);

        profileService.deleteUser(userId);

        // 饮食：先按餐食 ID 删条目，再删餐食
        verify(dietItemRepository).deleteByMealIdIn(Collections.singletonList(77));
        verify(dietMealRepository).deleteByUserId(userId);
        // 其余子表全部按 userId 清理
        verify(exerciseRecordRepository).deleteByUserId(userId);
        verify(savedRecipeRepository).deleteByUserId(userId);
        verify(nutritionReportRepository).deleteByUserId(userId);
        verify(aiConversationRecordRepository).deleteByUserId(userId);
        verify(historyRepository).deleteByUserId(userId);
        // 最后删用户本人
        verify(userRepository).deleteById(userId);
    }

    @Test
    @DisplayName("删号应撤销该用户全部分享令牌（owner 与 subject 两个方向）")
    void deleteUser_应撤销全部分享令牌() {
        Integer userId = 42;
        when(dietMealRepository.findByUserIdOrderByEatDateDesc(userId)).thenReturn(Collections.emptyList());

        profileService.deleteUser(userId);

        // 残留 share_token 意味着别人仍可查看"已删除用户"的健康数据，两个方向都必须删
        verify(shareTokenRepository).deleteByOwnerUserId(userId);
        verify(shareTokenRepository).deleteBySubjectUserId(userId);
    }

    @Test
    @DisplayName("删号应按依赖序执行：子表先删，用户表最后删")
    void deleteUser_子表先于用户表删除() {
        Integer userId = 42;
        when(dietMealRepository.findByUserIdOrderByEatDateDesc(userId))
                .thenReturn(Collections.singletonList(createMeal(1, userId)));
        when(dietItemRepository.deleteByMealIdIn(anyList())).thenReturn(1);

        profileService.deleteUser(userId);

        InOrder inOrder = inOrder(dietItemRepository, dietMealRepository, exerciseRecordRepository,
                savedRecipeRepository, nutritionReportRepository, shareTokenRepository,
                aiConversationRecordRepository, historyRepository, familyRelationRepo, userRepository);
        inOrder.verify(dietItemRepository).deleteByMealIdIn(anyList());
        inOrder.verify(dietMealRepository).deleteByUserId(userId);
        inOrder.verify(exerciseRecordRepository).deleteByUserId(userId);
        inOrder.verify(savedRecipeRepository).deleteByUserId(userId);
        inOrder.verify(nutritionReportRepository).deleteByUserId(userId);
        inOrder.verify(shareTokenRepository).deleteByOwnerUserId(userId);
        inOrder.verify(shareTokenRepository).deleteBySubjectUserId(userId);
        inOrder.verify(aiConversationRecordRepository).deleteByUserId(userId);
        inOrder.verify(historyRepository).deleteByUserId(userId);
        inOrder.verify(familyRelationRepo).deleteByGuardianId(userId);
        inOrder.verify(familyRelationRepo).deleteByWardId(userId);
        inOrder.verify(userRepository).deleteById(userId);
    }

    @Test
    @DisplayName("用户无餐食记录时不应触发按餐食删条目")
    void deleteUser_无餐食时不删条目() {
        Integer userId = 42;
        when(dietMealRepository.findByUserIdOrderByEatDateDesc(userId)).thenReturn(Collections.emptyList());

        profileService.deleteUser(userId);

        verify(dietItemRepository, never()).deleteByMealIdIn(anyList());
        verify(dietMealRepository).deleteByUserId(userId);
        verify(userRepository).deleteById(userId);
    }
}
