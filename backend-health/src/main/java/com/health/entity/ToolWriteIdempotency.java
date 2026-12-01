package com.health.entity;

import lombok.Data;

import javax.persistence.*;

/**
 * 写回幂等表（docs/191）。
 *
 * <p>解决"进程内缓存不跨实例、重启即丢"：同一次用户确认只有一个 {@code clientToken}，
 * 只要这个 token 在表里已经成功过一次，后续重放都直接回放首次结果，不重复落库。</p>
 *
 * <p><b>本类只负责"开发环境建表声明"</b>：开发环境 {@code ddl-auto=update} 由 Hibernate
 * 建表；生产 {@code ddl-auto=none}，表必须由
 * {@code db/migration/2026-11-13-wp11-tool-write-idempotency.sql} 手工建。</p>
 *
 * <p>运行期读写不走 JPA，而走 {@link com.health.service.ToolWriteIdempotencyStore} 的
 * JdbcTemplate：认领需要"INSERT 撞唯一索引即知别人已认领"的原子语义，JPA 的
 * save/merge 语义反而绕。故本类没有对应的 Repository。</p>
 *
 * <p><b>索引不在这里声明</b>：SQLite 方言不支持 ALTER TABLE ADD CONSTRAINT，
 * Hibernate 对 {@code @Index(unique = true)} 只会静默跳过，唯一性会悄悄丢失。
 * 唯一索引与过期索引统一由启动脚本 {@code db/tool_write_idempotency.sql} 创建
 * （与 {@code db/unique_constraints.sql} 同口径）。</p>
 */
@Data
@Entity
@Table(name = "tool_write_idempotency")
public class ToolWriteIdempotency {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Integer id;

    @Column(name = "user_id", nullable = false)
    private Integer userId;

    /** 写端点标识：{@code diet-add} / {@code exercise-add} */
    @Column(name = "connector", nullable = false, length = 32)
    private String connector;

    /** AI 侧在提议生成时分配的幂等令牌 */
    @Column(name = "client_token", nullable = false, length = 64)
    private String clientToken;

    /** {@code IN_PROGRESS}（已认领、正在写）/ {@code SUCCESS}（已写入，可回放） */
    @Column(name = "status", nullable = false, length = 16)
    private String status;

    /** 首次成功响应中的 data 载荷（JSON），重放时原样返回 */
    @Column(name = "result_json", columnDefinition = "TEXT")
    private String resultJson;

    /**
     * 请求内容指纹（docs/198）：SHA-256(规范化业务载荷)。
     *
     * <p>只有内容指纹一致才允许回放首次结果；不一致说明同一 token 被用于另一份内容，
     * 按冲突处理（409），不静默回放。旧版行该列为 NULL，同样按冲突处理。</p>
     */
    @Column(name = "request_hash", length = 64)
    private String requestHash;

    /** 认领时间（epoch 毫秒） */
    @Column(name = "created_at", nullable = false)
    private Long createdAt;

    /** 失效时间（epoch 毫秒）：IN_PROGRESS 为租约，SUCCESS 为保留期 */
    @Column(name = "expires_at", nullable = false)
    private Long expiresAt;
}
