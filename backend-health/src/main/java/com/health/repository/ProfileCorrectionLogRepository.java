package com.health.repository;

import com.health.entity.ProfileCorrectionLog;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;

public interface ProfileCorrectionLogRepository extends JpaRepository<ProfileCorrectionLog, Integer> {

    /** 同一轮次里同一字段、同一新值已经落过库：重放请求直接跳过。 */
    boolean existsByUserIdAndTurnRefAndFieldAndNewValue(
            Integer userId, String turnRef, String field, String newValue);

    /** 按时间倒序取某人的更正历史（追溯"谁在何时改的、改前是什么"）。 */
    List<ProfileCorrectionLog> findByUserIdOrderByIdDesc(Integer userId);
}
