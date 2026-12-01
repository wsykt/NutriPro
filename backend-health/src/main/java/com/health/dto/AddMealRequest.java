package com.health.dto;

import java.math.BigDecimal;

public class AddMealRequest {
    private String eatDate;
    private String mealType;
    private String remark;
    private java.util.List<MealItem> items;

    /**
     * 修改时的乐观并发版本号（docs/221）：必须与读取时返回的 revision 一致。
     * 新增记录时忽略该字段。
     */
    private Long expectedRevision;

    /** 修改的幂等令牌（docs/221）：同一 token + 同一内容重试只生效一次。 */
    private String clientToken;

    public AddMealRequest() {}

    public String getEatDate() { return eatDate; }
    public void setEatDate(String eatDate) { this.eatDate = eatDate; }
    public String getMealType() { return mealType; }
    public void setMealType(String mealType) { this.mealType = mealType; }
    public String getRemark() { return remark; }
    public void setRemark(String remark) { this.remark = remark; }
    public java.util.List<MealItem> getItems() { return items; }
    public void setItems(java.util.List<MealItem> items) { this.items = items; }
    public Long getExpectedRevision() { return expectedRevision; }
    public void setExpectedRevision(Long expectedRevision) { this.expectedRevision = expectedRevision; }
    public String getClientToken() { return clientToken; }
    public void setClientToken(String clientToken) { this.clientToken = clientToken; }

    public static class MealItem {
        private Integer foodId;
        private BigDecimal eatWeight;

        public MealItem() {}

        public Integer getFoodId() { return foodId; }
        public void setFoodId(Integer foodId) { this.foodId = foodId; }
        public BigDecimal getEatWeight() { return eatWeight; }
        public void setEatWeight(BigDecimal eatWeight) { this.eatWeight = eatWeight; }
    }
}
