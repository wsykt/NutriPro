package com.health.entity;

import lombok.Data;

import javax.persistence.*;

/**
 * 口令变更审计（WP-08）。
 *
 * 为什么单独一张表，不塞进 operation_log
 * ----------------------------------------
 * 1. operation_log 是"请求级"记录，90 天清理任务会整体删除；口令审计需要比普通操作日志
 *    留得更久，混在一起会被误删。
 * 2. operation_log 的语义是"这次写请求成没成功"，不包含目标账号与来源 IP；口令审计
 *    需要回答"谁、从哪、在什么时候、改了谁的密码、成功与否"。
 *
 * 不存口令材料
 * ------------
 * 只存 reasonCode（SUCCESS / USER_NOT_FOUND / OLD_PASSWORD_MISMATCH ...），
 * 不存旧口令、新口令、密码哈希或请求体。审计的目的是追责与排查，不是复现口令。
 */
@Data
@Entity
@Table(name = "password_audit_log",
        indexes = {
                @Index(name = "idx_pwd_audit_created", columnList = "createdAt"),
                @Index(name = "idx_pwd_audit_target", columnList = "targetUsername")
        })
public class PasswordAuditLog {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Integer id;

    /** 发起人 ID；未登录调用时为 null */
    private Integer actorId;

    /** 发起人用户名；未登录调用时为 null */
    private String actorUsername;

    /** 目标账号 ID；账号不存在时为 null */
    private Integer targetUserId;

    /** 目标账号用户名（来自请求，失败时也可记录） */
    private String targetUsername;

    /** true=口令已更新；false=校验失败或未更新 */
    private Boolean success;

    /** 结果码，不含任何口令内容 */
    private String reasonCode;

    /** 来源 IP（X-Forwarded-For 首个地址 / X-Real-IP / remoteAddr） */
    private String clientIp;

    private Long createdAt;
}
