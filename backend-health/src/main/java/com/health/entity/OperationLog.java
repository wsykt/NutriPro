package com.health.entity;

import lombok.Data;

import javax.persistence.*;

/**
 * 操作记录（T2 / 契约 C03）。
 *
 * 为什么需要
 * ----------
 * 前端切换账号时，在途的**写请求**会被 abort —— 但 abort 只中止客户端等待，
 * 服务端可能已经提交。这时候前端只能告诉用户"结果待确认"。
 *
 * 但"待确认"要有地方可确认。这张表就是那个地方：服务端按 operationId 记下
 * "谁在什么时候对哪个对象做了什么、结果如何"，用户回到原身份后可以查证。
 *
 * 不记请求体
 * ----------
 * 只记方法、路径、状态码。请求体可能含健康数据（饮食、体重、病史），
 * 落一份完整副本等于把敏感数据多存一遍，而查证只需要"成功还是失败"。
 */
@Data
@Entity
@Table(name = "operation_log",
        indexes = {
                @Index(name = "idx_op_actor", columnList = "actorId"),
                @Index(name = "idx_op_created", columnList = "createdAt")
        })
public class OperationLog {

    /** 客户端生成的 operationId，作为主键 —— 同一次操作重试不会产生两条 */
    @Id
    private String operationId;

    /** 发起人（登录账号） */
    private Integer actorId;

    /** 数据归属人（代管时是被代管人，否则等于 actorId） */
    private Integer subjectId;

    private String method;

    private String path;

    /** HTTP 状态码。请求还没结束时为 null。 */
    private Integer statusCode;

    /** 是否成功（2xx） */
    private Boolean success;

    private Long createdAt;

    private Long finishedAt;
}
