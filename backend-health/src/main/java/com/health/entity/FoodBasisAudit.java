package com.health.entity;

import lombok.Data;

import javax.persistence.*;

/**
 * 食物口径审核事件（docs/354 A、docs/355）。
 *
 * <p><b>为什么单独一张只追加表</b>：口径状态可以双向变化
 * （pending → confirmed → retracted → confirmed），给 food 加
 * "谁审的/何时审的/备注"三列只保留最后一次，撤回→再确认时证据与原因都会被覆盖；
 * 而 {@code operation_log} 只有 method/path/status/actor，没有 old→new 与原因。
 * 这张表回答"谁在什么时候、基于哪一版来源、把状态从什么改成什么、为什么"。</p>
 *
 * <p>只追加：不提供 update / delete 方法（Repository 也不暴露）。</p>
 */
@Data
@Entity
@Table(name = "food_basis_audit")
public class FoodBasisAudit {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long auditId;

    @Column(name = "food_id", nullable = false)
    private Integer foodId;

    /** CONFIRM / RETRACT / INVALIDATE（INVALIDATE 由通用食物编辑在来源或数值变更时写入） */
    @Column(name = "action", length = 16, nullable = false)
    private String action;

    @Column(name = "from_status", length = 32)
    private String fromStatus;

    @Column(name = "to_status", length = 32, nullable = false)
    private String toStatus;

    @Column(name = "reason", length = 500, nullable = false)
    private String reason;

    /** 审核员确认的来源版本（INVALIDATE 时为变更后的记录值） */
    @Column(name = "evidence_version", length = 200)
    private String evidenceVersion;

    /** 可追溯定位：表号 / 页码 / 行号等自由文本 */
    @Column(name = "evidence_locator", length = 300)
    private String evidenceLocator;

    /** 数值范围 + 口径（加工、生熟、可食部、单位、分母）快照，JSON */
    @Column(name = "evidence_json", columnDefinition = "TEXT")
    private String evidenceJson;

    @Column(name = "operator_id")
    private Integer operatorId;

    @Column(name = "operator_name", length = 64)
    private String operatorName;

    /** 客户端请求 ID（可选），用于把一次 HTTP 请求与审计行对上 */
    @Column(name = "request_id", length = 64)
    private String requestId;

    @Column(name = "created_at", nullable = false)
    private Long createdAt = System.currentTimeMillis();
}
