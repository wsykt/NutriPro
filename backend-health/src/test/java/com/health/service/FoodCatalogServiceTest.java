package com.health.service;

import com.health.entity.Food;
import com.health.repository.FoodRepository;
import org.junit.jupiter.api.Test;
import org.springframework.web.server.ResponseStatusException;
import java.math.BigDecimal;
import java.util.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

class FoodCatalogServiceTest {
    private Food food(int id, String status, String calorie) {
        Food food = new Food(); food.setFoodId(id); food.setFoodName("食物" + id);
        food.setFoodCategory("测试"); food.setStatus(status);
        food.setCalorie(calorie == null ? null : new BigDecimal(calorie));
        return food;
    }

    @Test void onlyApprovedDetailsCanBeRead() {
        FoodRepository repository = mock(FoodRepository.class);
        when(repository.findById(1)).thenReturn(Optional.of(food(1, "pending", "20")));
        assertThrows(ResponseStatusException.class, () -> new FoodService(repository, mock(FoodBasisReviewService.class)).catalogDetail(1));
        verify(repository, never()).findByCategory(anyString());
    }

    @Test @SuppressWarnings("unchecked") void statisticsIncludeZeroButExcludeMissingAndNegative() {
        FoodRepository repository = mock(FoodRepository.class);
        Food current = food(1, "approved", "20");
        when(repository.findById(1)).thenReturn(Optional.of(current));
        when(repository.findByCategory("测试")).thenReturn(Arrays.asList(current, food(2,"approved","0"),
                food(3,"approved","40"), food(4,"approved","60"), food(5,"approved",null), food(6,"approved","-1")));
        Map<String, Object> result = new FoodService(repository, mock(FoodBasisReviewService.class)).catalogDetail(1);
        Map<String, Object> stats = (Map<String, Object>) result.get("categoryStats");
        assertEquals(4, stats.get("validCalorieCount"));
        assertEquals(3L, stats.get("rank"));
        assertEquals(0, new BigDecimal("30").compareTo((BigDecimal) stats.get("median")));
        assertEquals(0, new BigDecimal("30").compareTo((BigDecimal) stats.get("average")));
    }

    @Test void invalidPageNeverQueriesTheDatabase() {
        FoodRepository repository = mock(FoodRepository.class);
        assertThrows(ResponseStatusException.class, () -> new FoodService(repository, mock(FoodBasisReviewService.class)).browseCatalog("", "", -1, 24));
        assertThrows(ResponseStatusException.class, () -> new FoodService(repository, mock(FoodBasisReviewService.class)).browseCatalog("", "", 0, 101));
        verifyNoInteractions(repository);
    }
}
