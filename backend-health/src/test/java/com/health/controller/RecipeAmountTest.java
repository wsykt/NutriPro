package com.health.controller;
import org.junit.jupiter.api.Test;
import java.math.BigDecimal;
import static org.junit.jupiter.api.Assertions.*;
class RecipeAmountTest {
    @Test void integerAndDecimalAmountsAreBothAccepted() {
        assertEquals(0, new BigDecimal("100").compareTo(RecipeController.parseAmount(100)));
        assertEquals(0, new BigDecimal("2.5").compareTo(RecipeController.parseAmount(2.5)));
        assertThrows(IllegalArgumentException.class, () -> RecipeController.parseAmount(-1));
        assertThrows(IllegalArgumentException.class, () -> RecipeController.parseAmount(null));
    }
}
