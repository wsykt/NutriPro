package com.health.repository;

import com.health.entity.PasswordAuditLog;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.stereotype.Repository;

import java.util.List;

@Repository
public interface PasswordAuditLogRepository extends JpaRepository<PasswordAuditLog, Integer> {

    /** 后台查看最近 50 条口令审计 */
    List<PasswordAuditLog> findTop50ByOrderByCreatedAtDesc();

    /** 按目标账号筛选，便于排查"某个账号是否被改过" */
    List<PasswordAuditLog> findTop50ByTargetUsernameOrderByCreatedAtDesc(String targetUsername);
}
