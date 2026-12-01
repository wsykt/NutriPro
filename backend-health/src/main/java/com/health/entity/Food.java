package com.health.entity;

import javax.persistence.*;
import java.math.BigDecimal;

@Entity
@Table(name = "food")
public class Food {
    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Integer foodId;

    @Column(name = "food_name", nullable = false)
    private String foodName;

    @Column(name = "food_category", nullable = false)
    private String foodCategory;

    @Column(name = "calorie")
    private BigDecimal calorie;

    @Column(name = "protein")
    private BigDecimal protein;

    @Column(name = "fat")
    private BigDecimal fat;

    @Column(name = "carb")
    private BigDecimal carb;

    @Column(name = "diet_fiber")
    private BigDecimal dietFiber;

    @Column(name = "gi_value")
    private BigDecimal giValue;

    @Column(name = "calcium")
    private BigDecimal calcium;

    @Column(name = "dha")
    private BigDecimal dha;

    @Column(name = "folic_acid")
    private BigDecimal folicAcid;

    @Column(name = "show_gi", columnDefinition = "INTEGER DEFAULT 0")
    private Integer showGi;

    @Column(name = "show_folic_acid", columnDefinition = "INTEGER DEFAULT 0")
    private Integer showFolicAcid;

    @Column(name = "show_dha", columnDefinition = "INTEGER DEFAULT 0")
    private Integer showDha;

    @Column(name = "status", columnDefinition = "TEXT DEFAULT 'approved'")
    private String status = "approved";

    @Column(name = "priority", columnDefinition = "INTEGER DEFAULT 0")
    private Integer priority = 0;

    // ==================== 口径证据（T8 / 契约 C02） ====================
    // 背景：这 6 个字段此前完全不存在，1149 条食物的生熟口径全部未知。
    // C02 要求「来源未证明每 100g 可食部时不能强填该口径」——
    // 所以默认全部 unknown，等有证据再逐条确认，**不做批量猜测**。

    /** 生/熟/加工/未知。未知是当前的真实状态，不是占位符。 */
    private String foodState = "unknown";

    /** 加工方式（煮/蒸/炸/烤…）。与 foodState 互补：熟食也可能有不同做法。 */
    private String preparationMethod;

    /** 营养数值的基准质量（通常 100）。null 表示来源未说明。 */
    // 显式列名：Hibernate 会把 basisMassG 推成 basis_mass_g，而库/迁移/健康检查用的是 basis_massg。
    @Column(name = "basis_massg")
    private java.math.BigDecimal basisMassG;

    /** 是否为"可食部"口径。null = 来源未说明，不能假设是。 */
    private Boolean edibleBasis;

    /** 来源版本（成分表版次 / 产品标签日期），用于追溯。 */
    private String sourceVersion;

    /** 口径审核状态：pending / confirmed / rejected。 */
    private String basisReviewStatus = "pending";

    public Food() {}

    public Integer getFoodId() { return foodId; }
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
    public String getStatus() { return status; }
    public void setStatus(String status) { this.status = status; }
    public Integer getPriority() { return priority; }
    public void setPriority(Integer priority) { this.priority = priority; }

    public String getFoodState() { return foodState; }
    public void setFoodState(String foodState) { this.foodState = foodState; }
    public String getPreparationMethod() { return preparationMethod; }
    public void setPreparationMethod(String preparationMethod) { this.preparationMethod = preparationMethod; }
    public java.math.BigDecimal getBasisMassG() { return basisMassG; }
    public void setBasisMassG(java.math.BigDecimal basisMassG) { this.basisMassG = basisMassG; }
    public Boolean getEdibleBasis() { return edibleBasis; }
    public void setEdibleBasis(Boolean edibleBasis) { this.edibleBasis = edibleBasis; }
    public String getSourceVersion() { return sourceVersion; }
    public void setSourceVersion(String sourceVersion) { this.sourceVersion = sourceVersion; }
    public String getBasisReviewStatus() { return basisReviewStatus; }
    public void setBasisReviewStatus(String basisReviewStatus) { this.basisReviewStatus = basisReviewStatus; }
}
