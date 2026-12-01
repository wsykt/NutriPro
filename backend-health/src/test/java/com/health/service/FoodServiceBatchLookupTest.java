package com.health.service;

import com.health.dto.FoodDTO;
import com.health.entity.Food;
import com.health.repository.FoodRepository;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.math.BigDecimal;
import java.util.Arrays;
import java.util.Collection;
import java.util.Collections;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyCollection;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.*;

/**
 * 食材批量查询的 N+1 收敛测试。
 *
 * <p>契约三条（缺一不可）：</p>
 * <ol>
 *   <li><b>精确命中只查 1 次</b>：N 个食材（含重复/空白）→ 一次 IN 查询；</li>
 *   <li><b>只有未命中的名字才回退模糊</b>：模糊查询次数 = 未命中名字数，
 *       不能把已命中的再查一遍；</li>
 *   <li><b>结果语义不变</b>：同名多条取首条（调用方按 priority 排序）、
 *       空白名不进结果、未知食材不出 key。</li>
 * </ol>
 */
@DisplayName("食物批量查询：N+1 收敛且语义不变")
class FoodServiceBatchLookupTest {

    private final FoodRepository repository = mock(FoodRepository.class);
    private final FoodService service = new FoodService(repository, mock(FoodBasisReviewService.class));

    private Food food(String name, int id) {
        Food f = new Food();
        f.setFoodId(id);
        f.setFoodName(name);
        f.setFoodCategory("测试类");
        f.setCalorie(BigDecimal.valueOf(100));
        return f;
    }

    @SuppressWarnings("unchecked")
    @Test
    @DisplayName("全部精确命中 → 只发 1 次查询（含重复/空白名）")
    void allExactHits_singleQuery() {
        when(repository.findByFoodNameIn(anyCollection()))
                .thenReturn(Arrays.asList(food("苹果", 1), food("香蕉", 2), food("牛奶", 3)));

        Map<String, FoodDTO> result = service.batchLookup(
                Arrays.asList("苹果", " 香蕉 ", "苹果", "牛奶", "", "  ", null));

        assertEquals(3, result.size());
        assertTrue(result.containsKey("苹果"));
        assertTrue(result.containsKey("香蕉"), "首尾空白应被 trim");
        assertTrue(result.containsKey("牛奶"));
        assertFalse(result.containsKey(""));

        verify(repository, times(1)).findByFoodNameIn(anyCollection());
        verify(repository, never()).findByNameExact(anyString());
        verify(repository, never()).searchByName(anyString());
        verifyNoMoreInteractions(repository);
    }

    @Test
    @DisplayName("精确未命中 → 只对未命中的名字做模糊查询")
    void misses_onlyFuzzyForMisses() {
        when(repository.findByFoodNameIn(anyCollection()))
                .thenReturn(Collections.singletonList(food("苹果", 1)));
        when(repository.searchByName("燕麦"))
                .thenReturn(Collections.singletonList(food("燕麦片", 2)));
        when(repository.searchByName("不存在")).thenReturn(Collections.emptyList());

        Map<String, FoodDTO> result = service.batchLookup(Arrays.asList("苹果", "燕麦", "不存在"));

        assertEquals(2, result.size());
        assertEquals("苹果", result.get("苹果").getFoodName());
        assertEquals("燕麦片", result.get("燕麦").getFoodName(), "模糊命中应回填原始 key");
        assertFalse(result.containsKey("不存在"));

        // 已精确命中的「苹果」不允许再被模糊查一次
        verify(repository, times(1)).searchByName("燕麦");
        verify(repository, times(1)).searchByName("不存在");
        verify(repository, never()).searchByName("苹果");
        verify(repository, times(2)).searchByName(anyString());
    }

    @Test
    @DisplayName("同名多条取首条（调用方按 priority DESC 排序）")
    void duplicateRows_takesFirst() {
        Food high = food("牛奶", 10);
        Food low = food("牛奶", 11);
        when(repository.findByFoodNameIn(anyCollection()))
                .thenReturn(Arrays.asList(high, low));

        Map<String, FoodDTO> result = service.batchLookup(Collections.singletonList("牛奶"));

        assertEquals(1, result.size());
        assertEquals(Integer.valueOf(10), result.get("牛奶").getFoodId());
    }

    @Test
    @DisplayName("空输入 → 不查库")
    void emptyInput_noQuery() {
        assertTrue(service.batchLookup(null).isEmpty());
        assertTrue(service.batchLookup(Collections.emptyList()).isEmpty());
        assertTrue(service.batchLookup(Arrays.asList(" ", null)).isEmpty());

        verify(repository, never()).findByFoodNameIn(any());
        verifyNoMoreInteractions(repository);
    }
}
