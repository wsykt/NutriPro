package com.health.repository;

import com.health.entity.Food;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Modifying;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;
import org.springframework.stereotype.Repository;

import java.math.BigDecimal;
import java.util.Collection;
import java.util.List;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.Pageable;

@Repository
public interface FoodRepository extends JpaRepository<Food, Integer> {
    @Query("SELECT f FROM Food f WHERE f.status = 'approved' AND (:keyword = '' OR f.foodName LIKE %:keyword%) AND (:category = '' OR f.foodCategory = :category)")
    Page<Food> browseApproved(@Param("keyword") String keyword, @Param("category") String category, Pageable pageable);

    @Query("SELECT DISTINCT f.foodCategory FROM Food f WHERE f.status = 'approved' ORDER BY f.foodCategory")
    List<String> approvedCategories();
    List<Food> findByStatus(String status);

    @Query("SELECT f FROM Food f WHERE f.foodName LIKE %:keyword% AND f.status = 'approved' ORDER BY f.priority DESC, f.foodId ASC")
    List<Food> searchByName(@Param("keyword") String keyword);

    @Query("SELECT f FROM Food f WHERE f.foodName = :name AND f.status = 'approved' ORDER BY f.priority DESC")
    List<Food> findByNameExact(@Param("name") String name);

    /**
     * 批量精确匹配（batchLookup 用）：把「N 个食材名 → N 次查询」收敛为 1 次。
     * 返回顺序按 priority DESC / foodId ASC，调用方对同名取首条即最高优先级。
     */
    @Query("SELECT f FROM Food f WHERE f.foodName IN :names AND f.status = 'approved' ORDER BY f.priority DESC, f.foodId ASC")
    List<Food> findByFoodNameIn(@Param("names") Collection<String> names);

    @Query("SELECT f FROM Food f WHERE f.foodCategory = :category AND f.status = 'approved' ORDER BY f.priority DESC, f.foodId ASC")
    List<Food> findByCategory(@Param("category") String category);

    @Query("SELECT f FROM Food f WHERE f.status = 'approved' ORDER BY f.priority DESC, f.foodId ASC")
    List<Food> findAllApproved();

    // ---------------- 口径审核状态迁移（docs/354 A、docs/355） ----------------
    // 用 WHERE 里的旧状态做 CAS：和 articles.casUpdateContent 同一手法，
    // "读到 pending 就算 pending" 在并发下不成立，条件必须进 WHERE 由数据库判。
    // COALESCE 把 NULL 规整成空串，避免 SQLite 的 NULL 比较恒为假导致永远 CAS 失败。

    /** pending/retracted → confirmed，同时把审核员确认的口径与来源版本写回记录。 */
    @Modifying(flushAutomatically = true, clearAutomatically = true)
    @Query(value = "UPDATE food SET basis_review_status = 'confirmed', "
            + "food_state = :foodState, preparation_method = :preparationMethod, "
            + "basis_massg = :basisMassG, edible_basis = :edibleBasis, "
            + "source_version = :sourceVersion "
            + "WHERE food_id = :foodId AND COALESCE(basis_review_status, '') = :fromStatus",
            nativeQuery = true)
    int casConfirmBasisReview(@Param("foodId") Integer foodId,
                              @Param("fromStatus") String fromStatus,
                              @Param("foodState") String foodState,
                              @Param("preparationMethod") String preparationMethod,
                              @Param("basisMassG") BigDecimal basisMassG,
                              @Param("edibleBasis") Integer edibleBasis,
                              @Param("sourceVersion") String sourceVersion);

    /** confirmed → retracted。 */
    @Modifying(flushAutomatically = true, clearAutomatically = true)
    @Query(value = "UPDATE food SET basis_review_status = 'retracted' "
            + "WHERE food_id = :foodId AND COALESCE(basis_review_status, '') = :fromStatus",
            nativeQuery = true)
    int casRetractBasisReview(@Param("foodId") Integer foodId,
                              @Param("fromStatus") String fromStatus);

    /** confirmed → pending：来源或关键数值变更后既有确认失效。 */
    @Modifying(flushAutomatically = true, clearAutomatically = true)
    @Query(value = "UPDATE food SET basis_review_status = 'pending' "
            + "WHERE food_id = :foodId AND COALESCE(basis_review_status, '') = 'confirmed'",
            nativeQuery = true)
    int casInvalidateBasisReview(@Param("foodId") Integer foodId);
}
