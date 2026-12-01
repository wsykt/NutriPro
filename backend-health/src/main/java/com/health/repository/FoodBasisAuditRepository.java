package com.health.repository;

import com.health.entity.FoodBasisAudit;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;

/** 口径审核事件（只追加，不暴露 update/delete）。 */
public interface FoodBasisAuditRepository extends JpaRepository<FoodBasisAudit, Long> {

    List<FoodBasisAudit> findByFoodIdOrderByAuditIdAsc(Integer foodId);

    long countByFoodId(Integer foodId);
}
