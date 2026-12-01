package com.health.dto;

import com.fasterxml.jackson.annotation.JsonInclude;

import java.math.BigDecimal;

public class FoodDTO {
    private Integer foodId;
    private String foodName;
    private String foodCategory;
    private BigDecimal calorie;
    private BigDecimal protein;
    private BigDecimal fat;
    private BigDecimal carb;
    private BigDecimal dietFiber;
    private BigDecimal giValue;
    private BigDecimal calcium;
    private BigDecimal dha;
    private BigDecimal folicAcid;
    private Integer showGi;
    private Integer showFolicAcid;
    private Integer showDha;

    /**
     * 记录的身份条件（docs/144）。
     *
     * <p>为什么必须暴露：`黑豆` 和 `黑豆(生)` 是两条不同记录，差别不是"数值高低"
     * 而是**状态不同**。之前这些字段只在库里、目录接口不返回，
     * 调用方只能去解析名称括号 —— 那等于把结构化信息当文本猜。</p>
     *
     * <p>当前这些列大多是 NULL（历史数据未填），所以调用方仍需在为空时
     * 回退到名称解析；但只要有人填了，就会自动生效。</p>
     */
    private String foodState;
    private String preparationMethod;
    private java.math.BigDecimal basisMassG;
    private Boolean edibleBasis;
    private String sourceVersion;

    /**
     * 口径审核状态（用途门禁，docs/340 §4.1）。
     *
     * <p><b>必须始终出现在 JSON 里</b>：{@code application.yml} 是
     * {@code default-property-inclusion: non_null}，而库里该列目前大面积是 NULL；
     * 不加 {@code ALWAYS} 时键会整个消失，AI 侧会把「状态缺失」误判成
     * 「契约缺口」({@code FOOD_BASIS_FIELD_ABSENT})。这两种问题必须能分开，
     * 所以值为 null 时这个键也要出现。</p>
     *
     * <p>原样透传库值：不把 null 补成 pending/confirmed，也不改写取值。</p>
     */
    @JsonInclude(JsonInclude.Include.ALWAYS)
    private String basisReviewStatus;

    public FoodDTO() {}

    public Integer getFoodId() { return foodId; }
    public String getSourceRecordId() { return foodId == null ? null : "food:" + foodId; }
    public String getNutritionBasis() { return "每100克可食部"; }
    public void setFoodId(Integer foodId) { this.foodId = foodId; }
    public String getFoodName() { return foodName; }
    public void setFoodName(String foodName) { this.foodName = foodName; }
    public String getFoodCategory() { return foodCategory; }
    public void setFoodCategory(String foodCategory) { this.foodCategory = foodCategory; }
    public BigDecimal getCalorie() { return calorie; }
    public void setCalorie(BigDecimal calorie) { this.calorie = calorie; }
    public BigDecimal getProtein() { return protein; }
    public void setProtein(BigDecimal protein) { this.protein = protein; }
    public BigDecimal getFat() { return fat; }
    public void setFat(BigDecimal fat) { this.fat = fat; }
    public BigDecimal getCarb() { return carb; }
    public void setCarb(BigDecimal carb) { this.carb = carb; }
    public BigDecimal getDietFiber() { return dietFiber; }
    public void setDietFiber(BigDecimal dietFiber) { this.dietFiber = dietFiber; }
    public BigDecimal getGiValue() { return giValue; }
    public void setGiValue(BigDecimal giValue) { this.giValue = giValue; }
    public BigDecimal getCalcium() { return calcium; }
    public void setCalcium(BigDecimal calcium) { this.calcium = calcium; }
    public BigDecimal getDha() { return dha; }
    public void setDha(BigDecimal dha) { this.dha = dha; }
    public BigDecimal getFolicAcid() { return folicAcid; }
    public void setFolicAcid(BigDecimal folicAcid) { this.folicAcid = folicAcid; }
    public Integer getShowGi() { return showGi; }
    public void setShowGi(Integer showGi) { this.showGi = showGi; }
    public Integer getShowFolicAcid() { return showFolicAcid; }
    public void setShowFolicAcid(Integer showFolicAcid) { this.showFolicAcid = showFolicAcid; }
    public Integer getShowDha() { return showDha; }
    public void setShowDha(Integer showDha) { this.showDha = showDha; }
    public String getBasisReviewStatus() { return basisReviewStatus; }
    public void setBasisReviewStatus(String basisReviewStatus) { this.basisReviewStatus = basisReviewStatus; }
}
