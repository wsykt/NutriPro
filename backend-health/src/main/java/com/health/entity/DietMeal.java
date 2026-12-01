package com.health.entity;

import javax.persistence.*;
import java.time.LocalDateTime;

@Entity
@Table(name = "diet_meal")
public class DietMeal {
    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Integer mealId;

    @Column(name = "user_id", nullable = false)
    private Integer userId;

    @Column(name = "eat_date", nullable = false)
    private String eatDate;

    @Column(name = "meal_type", nullable = false)
    private String mealType;

    @Column(name = "remark")
    private String remark;

    @Column(name = "created_at")
    private LocalDateTime createdAt = LocalDateTime.now();

    /**
     * 乐观并发版本号（docs/221）：新增为 0，每次修改 +1。
     *
     * <p>两个客户端基于同一版本各改一次时，后提交的 UPDATE 会因版本不匹配失败，
     * 而不是无声覆盖前一次修改。删除同样要求携带版本号。</p>
     *
     * <p>不加 {@code nullable = false}：SQLite 无法给已有数据的表直接加非空列，
     * 由 {@code DataInitializer} 在启动时补列并回填 0。</p>
     */
    @Version
    @Column(name = "revision")
    private Long revision;

    public DietMeal() {}

    public Integer getMealId() { return mealId; }
    public void setMealId(Integer mealId) { this.mealId = mealId; }
    public Integer getUserId() { return userId; }
    public void setUserId(Integer userId) { this.userId = userId; }
    public String getEatDate() { return eatDate; }
    public void setEatDate(String eatDate) { this.eatDate = eatDate; }
    public String getMealType() { return mealType; }
    public void setMealType(String mealType) { this.mealType = mealType; }
    public String getRemark() { return remark; }
    public void setRemark(String remark) { this.remark = remark; }
    public LocalDateTime getCreatedAt() { return createdAt; }
    public void setCreatedAt(LocalDateTime createdAt) { this.createdAt = createdAt; }
    public Long getRevision() { return revision; }
    public void setRevision(Long revision) { this.revision = revision; }
}
