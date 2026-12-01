package com.health.repository;

import com.health.entity.DietMeal;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Modifying;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;
import org.springframework.stereotype.Repository;

import java.util.List;

@Repository
public interface DietMealRepository extends JpaRepository<DietMeal, Integer> {
    List<DietMeal> findByUserIdAndEatDate(Integer userId, String eatDate);
    List<DietMeal> findByUserIdOrderByEatDateDesc(Integer userId);

    /** 删号时按用户清理（ProfileService.deleteUser 级联删除用） */
    int deleteByUserId(Integer userId);

    /**
     * 修改一餐时的"字段更新 + 版本自增 + 版本比对"单语句 CAS（docs/221 修订）。
     *
     * <p>为什么不用 {@code OPTIMISTIC_FORCE_INCREMENT}：该锁会在提交阶段额外发一次
     * 版本自增 UPDATE，而餐次字段有变化时 Hibernate 的脏更新本身也会让 @Version
     * 自增一次，两者叠加使一次修改实际上升 2 个版本。调用方按"成功即 +1"返回版本号，
     * 客户端拿到的就会比库里小 1，下一次修改必然 409（2026-11-14 迁移演练发现）。</p>
     *
     * <p>改成显式 CAS 后：只改明细（餐次字段没变）也会执行这一条 UPDATE，版本
     * 一定 +1；{@code WHERE revision = expectedRevision} 保证别人抢先改过时影响
     * 0 行，由调用方返回 409，不会静默覆盖。返回 1 表示成功，0 表示版本已变。</p>
     */
    @Modifying
    @Query(value = "UPDATE diet_meal SET eat_date = :eatDate, meal_type = :mealType, "
            + "remark = :remark, revision = revision + 1 "
            + "WHERE meal_id = :mealId AND revision = :expectedRevision", nativeQuery = true)
    int casUpdateMeal(@Param("mealId") Integer mealId,
                      @Param("expectedRevision") long expectedRevision,
                      @Param("eatDate") String eatDate,
                      @Param("mealType") String mealType,
                      @Param("remark") String remark);
}
