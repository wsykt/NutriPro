package com.health.service;

import com.health.entity.Food;
import com.health.repository.FoodRepository;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.math.BigDecimal;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyCollection;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.*;

/**
 * 通用食物编辑与口径审批的关系（docs/354 A、docs/355）。
 *
 * <p>两条边界：① 编辑路径<b>不能</b>直接改 {@code basisReviewStatus}（否则"改分类"
 * 就能把记录标成已确认）；② 改了来源或关键数值，既有确认必须失效，否则审核过的
 * 数字可以被悄悄替换后继续进数值图表。</p>
 */
@DisplayName("食物编辑：不绕开审批迁移，来源/数值变更使确认失效")
class FoodEditInvalidationTest {

    final FoodRepository foods = mock(FoodRepository.class);
    final FoodBasisReviewService review = mock(FoodBasisReviewService.class);
    final FoodService service = new FoodService(foods, review);

    private Food existing() {
        Food f = new Food();
        f.setFoodId(358);
        f.setFoodName("菠菜");
        f.setFoodCategory("蔬菜");
        f.setProtein(new BigDecimal("2.6"));
        f.setBasisReviewStatus("confirmed");
        f.setStatus("approved");
        return f;
    }

    @Test
    @DisplayName("只改名称 → 不触发失效")
    void nameOnlyEditDoesNotInvalidate() {
        Food row = existing();
        when(foods.findById(358)).thenReturn(Optional.of(row));

        Food updated = new Food();
        updated.setFoodName("菠菜（新）");
        Food result = service.updateFood(358, updated, 7, "admin");

        assertEquals("菠菜（新）", result.getFoodName());
        assertEquals("confirmed", result.getBasisReviewStatus());
        verify(review, never()).invalidateIfConfirmed(any(), anyCollection(), any(), any());
    }

    @Test
    @DisplayName("关键数值变更 → 调用失效迁移，返回对象同步为 pending")
    void numericChangeInvalidatesConfirmation() {
        Food row = existing();
        when(foods.findById(358)).thenReturn(Optional.of(row));
        when(review.invalidateIfConfirmed(any(Food.class), anyCollection(), eq(7), eq("admin")))
                .thenReturn(true);

        Food updated = new Food();
        updated.setProtein(new BigDecimal("2.9"));
        Food result = service.updateFood(358, updated, 7, "admin");

        assertEquals("pending", result.getBasisReviewStatus());
        verify(review).invalidateIfConfirmed(any(Food.class),
                argThat(fields -> fields.contains("protein")), eq(7), eq("admin"));
    }

    @Test
    @DisplayName("编辑请求带 basisReviewStatus=confirmed 也不会被采纳")
    void editCannotForgeBasisStatus() {
        Food row = existing();
        row.setBasisReviewStatus("pending");
        when(foods.findById(358)).thenReturn(Optional.of(row));

        Food updated = new Food();
        updated.setBasisReviewStatus("confirmed");
        updated.setFoodName("菠菜2");
        Food result = service.updateFood(358, updated, 7, "admin");

        assertEquals("pending", result.getBasisReviewStatus());
        verify(review, never()).invalidateIfConfirmed(any(), anyCollection(), any(), any());
    }

    @Test
    @DisplayName("来源版本变更 → 触发失效迁移")
    void sourceVersionChangeInvalidatesConfirmation() {
        Food row = existing();
        row.setSourceVersion("第6版 2018");
        when(foods.findById(358)).thenReturn(Optional.of(row));
        when(review.invalidateIfConfirmed(any(Food.class), anyCollection(), eq(7), eq("admin")))
                .thenReturn(true);

        Food updated = new Food();
        updated.setSourceVersion("第7版 2024");
        Food result = service.updateFood(358, updated, 7, "admin");

        assertEquals("pending", result.getBasisReviewStatus());
        verify(review).invalidateIfConfirmed(any(Food.class),
                argThat(fields -> fields.contains("sourceVersion")), eq(7), eq("admin"));
    }
}
