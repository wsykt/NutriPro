package com.health.util.nutrition;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/**
 * 一次份量换算的结果：克重 + 可信度 + 假设码 + 状态口径。
 *
 * <p>克重可以为 null —— 那是「换算不出来」，不是 0。调用方必须尊重
 * {@link #isUsable()} 而不是拿 null 去乘。</p>
 */
public final class PortionResolution {

    private final BigDecimal grams;
    private final ConversionConfidence confidence;
    private final PortionUnit unit;
    private final FoodState state;
    private final List<String> assumptions;

    private PortionResolution(BigDecimal grams, ConversionConfidence confidence,
                              PortionUnit unit, FoodState state, List<String> assumptions) {
        this.grams = grams;
        this.confidence = confidence;
        this.unit = unit;
        this.state = state;
        this.assumptions = Collections.unmodifiableList(new ArrayList<String>(assumptions));
    }

    public static PortionResolution exact(BigDecimal grams, PortionUnit unit, FoodState state) {
        return new PortionResolution(grams, ConversionConfidence.EXACT, unit, state,
                Collections.<String>emptyList());
    }

    public static PortionResolution approximate(BigDecimal grams, PortionUnit unit, FoodState state,
                                                String assumptionCode) {
        List<String> codes = new ArrayList<String>();
        codes.add(assumptionCode);
        return new PortionResolution(grams, ConversionConfidence.APPROXIMATE, unit, state, codes);
    }

    public static PortionResolution unresolved(PortionUnit unit, FoodState state, String issueCode) {
        List<String> codes = new ArrayList<String>();
        codes.add(issueCode);
        return new PortionResolution(null, ConversionConfidence.UNRESOLVED, unit, state, codes);
    }

    public BigDecimal getGrams() { return grams; }
    public ConversionConfidence getConfidence() { return confidence; }
    public PortionUnit getUnit() { return unit; }
    public FoodState getState() { return state; }
    public List<String> getAssumptions() { return assumptions; }

    public boolean isUsable() {
        return grams != null && grams.compareTo(BigDecimal.ZERO) > 0
                && confidence != ConversionConfidence.UNRESOLVED;
    }
}
