package com.health.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.SerializationFeature;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.dao.DataAccessException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * 写回幂等存储（WP-11，取代 WP-05 的进程内缓存）。
 *
 * <p><b>为什么落表</b>：进程内缓存多实例不安全、重启即丢。"提交成功但响应超时"后的重试
 * 一旦落到另一个实例（或重启后的新进程），缓存里查不到 token，就会写出第二条记录。
 * 表 + 唯一索引是唯一能跨实例、跨重启裁决"这个 token 已经写过了"的地方。</p>
 *
 * <p><b>语义</b>（docs/191，docs/198 补充内容冲突）：</p>
 * <ol>
 *   <li><b>同 token + 同内容</b>才回放首次成功结果（控制器补 {@code deduplicated: true}）；</li>
 *   <li><b>同 token + 不同内容</b>返回 {@code CONFLICT}，绝不静默回放旧结果；</li>
 *   <li><b>历史行没有指纹</b>（{@code request_hash} 为 NULL）无法证明内容一致，按冲突处理；</li>
 *   <li>失败不缓存：写失败时删掉认领行，重试可重新认领；</li>
 *   <li>同 token 并发请求串行化：唯一索引保证只有一个请求认领成功，其余等待/回放/冲突。</li>
 * </ol>
 *
 * <p><b>内容指纹</b>：{@link #fingerprint(Map)} 对"实际会写入的业务载荷"做规范化 JSON
 * （key 排序）后取 SHA-256。调用方必须在参数校验、默认值补全、截断之后再计算，
 * 保证"重试同一份内容"与"改了任何会落库的字段"能被稳定区分。</p>
 *
 * <p><b>两阶段认领</b>：先 INSERT 一行 {@code IN_PROGRESS}（独立提交，立即可被其他实例看见），
 * 再在业务事务内把这一行 UPDATE 成 {@code SUCCESS} + 结果 JSON。业务事务回滚时
 * 认领行不会变成成功态，因此不会出现"标记已写但数据没落库"。</p>
 *
 * <p><b>崩溃兜底</b>：认领时写的是短租约（{@link #DEFAULT_LEASE_MS}），进程在认领后崩溃时，
 * 该 token 最多被锁一个租约时长，过期后重试可以重新认领；成功行保留
 * {@link #DEFAULT_RETENTION_MS}，到期由定时任务清理。</p>
 */
@Slf4j
@Component
public class ToolWriteIdempotencyStore {

    /** 饮食写回端点标识 */
    public static final String CONNECTOR_DIET_ADD = "diet-add";

    /**
     * 一餐修改的幂等通道（docs/221）：与写回 diet-add 共用同一张表、同一套
     * 「同 token 同内容回放 / 不同内容 409 / 失败释放」语义，只是通道名不同，
     * 避免修改类操作被写回幂等键误判为重复。
     */
    public static final String CONNECTOR_DIET_MEAL_UPDATE = "diet-meal-update";

    /** 一餐删除的幂等通道（docs/221），语义同上。 */
    public static final String CONNECTOR_DIET_MEAL_DELETE = "diet-meal-delete";
    /** 运动写回端点标识 */
    public static final String CONNECTOR_EXERCISE_ADD = "exercise-add";

    /** 成功结果保留期：与 AI 侧重试窗口一致（24h） */
    static final long DEFAULT_RETENTION_MS = 24L * 60 * 60 * 1000;
    /** 认领租约：进程崩溃后，该 token 最迟多久可被重新认领 */
    static final long DEFAULT_LEASE_MS = 60L * 1000;
    /** 同 token 并发请求最长等待首笔完成的时间 */
    static final long DEFAULT_WAIT_MS = 1500L;
    private static final long POLL_INTERVAL_MS = 100L;

    private static final String STATUS_IN_PROGRESS = "IN_PROGRESS";
    private static final String STATUS_SUCCESS = "SUCCESS";

    private static final String INSERT_SQL =
            "INSERT INTO tool_write_idempotency "
                    + "(user_id, connector, client_token, status, result_json, request_hash, claim_id, created_at, expires_at) "
                    + "VALUES (?, ?, ?, '" + STATUS_IN_PROGRESS + "', NULL, ?, ?, ?, ?)";
    private static final String SELECT_SQL =
            "SELECT status, result_json, request_hash, claim_id, expires_at FROM tool_write_idempotency "
                    + "WHERE user_id = ? AND connector = ? AND client_token = ?";
    /**
     * 只允许认领者推进自己的认领行：{@code claim_id} 必须匹配。
     *
     * <p>租约过期被他人接管后，旧执行者手里的 {@code claim_id} 已经不再是当前行，
     * 这里会更新 0 行并抛错，从而"迟到者不能把别人认领的行标记成自己写成功"。</p>
     */
    private static final String MARK_SUCCESS_SQL =
            "UPDATE tool_write_idempotency SET status = '" + STATUS_SUCCESS + "', result_json = ?, expires_at = ? "
                    + "WHERE user_id = ? AND connector = ? AND client_token = ? AND claim_id = ? "
                    + "AND status = '" + STATUS_IN_PROGRESS + "'";
    private static final String DELETE_IN_PROGRESS_SQL =
            "DELETE FROM tool_write_idempotency "
                    + "WHERE user_id = ? AND connector = ? AND client_token = ? AND claim_id = ? "
                    + "AND status = '" + STATUS_IN_PROGRESS + "'";
    private static final String DELETE_EXPIRED_KEY_SQL =
            "DELETE FROM tool_write_idempotency "
                    + "WHERE user_id = ? AND connector = ? AND client_token = ? AND expires_at <= ?";
    private static final String DELETE_EXPIRED_SQL =
            "DELETE FROM tool_write_idempotency WHERE expires_at <= ?";

    private static final RowMapper<StoredRow> ROW_MAPPER = (rs, rowNum) -> new StoredRow(
            rs.getString("status"), rs.getString("result_json"),
            rs.getString("request_hash"), rs.getString("claim_id"), rs.getLong("expires_at"));

    /** 指纹序列化器：key 排序，保证同一份业务载荷在不同实例/不同 put 顺序下得到同一摘要。 */
    private static final ObjectMapper FINGERPRINT_MAPPER =
            new ObjectMapper().configure(SerializationFeature.ORDER_MAP_ENTRIES_BY_KEYS, true);

    private final JdbcTemplate jdbc;
    private final ObjectMapper objectMapper = new ObjectMapper();
    private final long retentionMs;
    private final long leaseMs;
    private final long waitMs;

    @Autowired
    public ToolWriteIdempotencyStore(JdbcTemplate jdbc) {
        this(jdbc, DEFAULT_RETENTION_MS, DEFAULT_LEASE_MS, DEFAULT_WAIT_MS);
    }

    /** 包内可见：便于单测把租约/等待时间调小，不必真的 sleep 一分钟。 */
    ToolWriteIdempotencyStore(JdbcTemplate jdbc, long retentionMs, long leaseMs, long waitMs) {
        this.jdbc = jdbc;
        this.retentionMs = retentionMs;
        this.leaseMs = leaseMs;
        this.waitMs = waitMs;
    }

    // ==================== 认领 ====================

    /**
     * 认领一个 token，并登记本次请求的内容指纹。
     *
     * @param contentHash 本次"实际会写入"的业务载荷指纹；已成功行必须指纹一致才回放
     * @return {@code ACQUIRED} 表示本次请求负责落库；{@code DONE} 表示已有成功结果且内容一致，可回放；
     *         {@code CONFLICT} 表示同 token 已写入过<b>不同内容</b>（或历史行没有指纹），本次不写；
     *         {@code BUSY} 表示另一笔同 token 请求正在写、等待超时（本次不写，让调用方稍后重试）
     */
    public Claim claim(Integer userId, String connector, String clientToken, String contentHash) {
        long now = System.currentTimeMillis();
        // 每笔认领一个凭证：只有它能把这一行推进成功态或释放，避免过期接管后被旧执行者误改
        String claimId = newClaimId();
        // 先清掉同键的过期行（成功保留期已到，或崩溃后租约已过），否则唯一索引会挡住重新认领
        jdbc.update(DELETE_EXPIRED_KEY_SQL, userId, connector, clientToken, now);
        try {
            jdbc.update(INSERT_SQL, userId, connector, clientToken, contentHash, claimId, now, now + leaseMs);
            return Claim.acquired(claimId);
        } catch (DataAccessException e) {
            StoredRow existing = find(userId, connector, clientToken);
            if (existing == null) {
                // 不是唯一键冲突（表缺失 / 连不上 / 锁冲突）：不能让调用方误以为"没写过"，上抛让端点 503
                throw e;
            }
            if (STATUS_SUCCESS.equals(existing.status)) {
                return replayOrConflict(existing, contentHash);
            }
            return awaitDone(userId, connector, clientToken, contentHash);
        }
    }

    /** 已成功行：指纹一致才回放；不一致或历史行没有指纹（NULL）一律冲突。 */
    private Claim replayOrConflict(StoredRow existing, String contentHash) {
        if (!sameContent(existing.requestHash, contentHash)) {
            return Claim.conflict();
        }
        Map<String, Object> data = readResult(existing.resultJson);
        return data == null ? Claim.busy() : Claim.done(data);
    }

    /** 两侧指纹都存在且相等才算同内容；NULL / 空串（docs/191 升级前的行）无法证明一致。 */
    private static boolean sameContent(String stored, String current) {
        return stored != null && !stored.isEmpty()
                && current != null && !current.isEmpty()
                && stored.equals(current);
    }

    /**
     * 计算请求内容指纹：规范化 JSON（key 排序）+ SHA-256 十六进制。
     *
     * <p>调用方只在参数校验、默认值补全、长度截断之后调用，指纹因此等价于"将要落库的内容"。</p>
     */
    public static String fingerprint(Map<String, Object> canonical) {
        try {
            byte[] json = FINGERPRINT_MAPPER.writeValueAsBytes(canonical);
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] digest = md.digest(json);
            StringBuilder hex = new StringBuilder(digest.length * 2);
            for (byte b : digest) {
                hex.append(Character.forDigit((b >> 4) & 0xF, 16));
                hex.append(Character.forDigit(b & 0xF, 16));
            }
            return hex.toString();
        } catch (Exception e) {
            throw new IllegalStateException("请求内容指纹计算失败", e);
        }
    }

    /**
     * 业务事务内调用：把认领行推进为成功态并写入首次结果。
     *
     * <p>与业务写入同一个事务：标记失败会让业务写入一起回滚，不会出现
     * "记录写了、幂等表说没写"（或反过来）。</p>
     *
     * @param claimId 本次认领得到的凭证；只更新凭证匹配的 IN_PROGRESS 行
     * @throws IllegalStateException 认领已过期并被他人接管（或凭证缺失）：本次写入必须回滚
     */
    public void markSuccess(Integer userId, String connector, String clientToken,
                            String claimId, Map<String, Object> data) {
        if (claimId == null || claimId.isEmpty()) {
            throw new IllegalStateException("缺少认领凭证，拒绝提交本次写入");
        }
        long now = System.currentTimeMillis();
        String json = writeResult(data);
        int updated = jdbc.update(MARK_SUCCESS_SQL, json, now + retentionMs,
                userId, connector, clientToken, claimId);
        if (updated != 1) {
            throw new IllegalStateException("幂等认领已失效，拒绝提交本次写入");
        }
    }

    /**
     * 业务写入失败后的补偿：删掉<b>自己</b>的认领行，使同一 token 可以立刻重试（失败不缓存）。
     *
     * <p>带认领凭证删除：如果租约已过期且被他人接管，旧执行者的补偿不能删掉新认领，
     * 否则新执行者会在无保护的情况下写入。凭证缺失时不动任何行（fail-closed）。</p>
     */
    public void release(Integer userId, String connector, String clientToken, String claimId) {
        if (claimId == null || claimId.isEmpty()) {
            log.warn("缺少认领凭证，跳过释放（不删除他人认领）: {}/{}/{}", userId, connector, clientToken);
            return;
        }
        try {
            jdbc.update(DELETE_IN_PROGRESS_SQL, userId, connector, clientToken, claimId);
        } catch (RuntimeException e) {
            // 补偿失败不掩盖原异常：认领行会在租约到期后自动可重新认领
            log.warn("幂等认领释放失败（依赖 {}ms 租约过期回收）: {}", leaseMs, e.getMessage());
        }
    }

    // ==================== 过期清理 ====================

    /** 删除所有已过期行，返回删除条数。 */
    public int purgeExpired() {
        return jdbc.update(DELETE_EXPIRED_SQL, System.currentTimeMillis());
    }

    /**
     * 每天清理一次过期幂等行（默认 03:23，避开业务高峰与操作日志清理的 03:17）。
     *
     * <p>单条成功行很小，但写回是长期高频动作，不清理会无限增长；兜底比"精确"
     * 更重要，失败只告警，等下一次。</p>
     */
    @Scheduled(cron = "${tool-write-idempotency.cleanup-cron:0 23 3 * * ?}")
    public void scheduledCleanup() {
        try {
            int deleted = purgeExpired();
            if (deleted > 0) {
                log.info("清理写回幂等记录 {} 条", deleted);
            }
        } catch (RuntimeException e) {
            log.warn("写回幂等记录清理失败: {}", e.getMessage());
        }
    }

    // ==================== 内部 ====================

    private Claim awaitDone(Integer userId, String connector, String clientToken, String contentHash) {
        long deadline = System.currentTimeMillis() + waitMs;
        while (System.currentTimeMillis() < deadline) {
            try {
                Thread.sleep(POLL_INTERVAL_MS);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                return Claim.busy();
            }
            StoredRow row = find(userId, connector, clientToken);
            if (row == null) {
                return Claim.busy();
            }
            if (STATUS_SUCCESS.equals(row.status)) {
                return replayOrConflict(row, contentHash);
            }
        }
        return Claim.busy();
    }

    private StoredRow find(Integer userId, String connector, String clientToken) {
        List<StoredRow> rows = jdbc.query(SELECT_SQL, ROW_MAPPER, userId, connector, clientToken);
        return rows.isEmpty() ? null : rows.get(0);
    }

    private String writeResult(Map<String, Object> data) {
        try {
            return objectMapper.writeValueAsString(data);
        } catch (Exception e) {
            throw new IllegalStateException("幂等结果序列化失败", e);
        }
    }

    private Map<String, Object> readResult(String json) {
        if (json == null || json.isEmpty()) {
            return null;
        }
        try {
            return objectMapper.readValue(json, new TypeReference<Map<String, Object>>() { });
        } catch (Exception e) {
            log.warn("幂等结果反序列化失败，按未完成处理: {}", e.getMessage());
            return null;
        }
    }

    private static final class StoredRow {
        final String status;
        final String resultJson;
        final String requestHash;
        final String claimId;
        final long expiresAt;

        StoredRow(String status, String resultJson, String requestHash, String claimId, long expiresAt) {
            this.status = status;
            this.resultJson = resultJson;
            this.requestHash = requestHash;
            this.claimId = claimId;
            this.expiresAt = expiresAt;
        }
    }

    /** 认领凭证：32 位十六进制，仅用于区分"这一笔认领"与之后接管同一 token 的认领。 */
    private static String newClaimId() {
        return UUID.randomUUID().toString().replace("-", "");
    }

    /** 认领结果。 */
    public static final class Claim {
        private static final Claim BUSY =
                new Claim(false, true, false, null, Collections.<String, Object>emptyMap());
        private static final Claim CONFLICT =
                new Claim(false, false, true, null, Collections.<String, Object>emptyMap());

        private final boolean acquired;
        private final boolean busy;
        private final boolean conflict;
        private final String claimId;
        private final Map<String, Object> data;

        private Claim(boolean acquired, boolean busy, boolean conflict,
                      String claimId, Map<String, Object> data) {
            this.acquired = acquired;
            this.busy = busy;
            this.conflict = conflict;
            this.claimId = claimId;
            this.data = data;
        }

        public static Claim acquired(String claimId) {
            return new Claim(true, false, false, claimId, Collections.<String, Object>emptyMap());
        }

        public static Claim busy() {
            return BUSY;
        }

        /** 同 token 已写入过不同内容（或历史行没有指纹），本次不得写入也不得回放。 */
        public static Claim conflict() {
            return CONFLICT;
        }

        public static Claim done(Map<String, Object> data) {
            return new Claim(false, false, false, null, new LinkedHashMap<>(data));
        }

        /** 本次请求负责落库 */
        public boolean isAcquired() {
            return acquired;
        }

        /** 另一笔同 token 请求正在写，本次不写 */
        public boolean isBusy() {
            return busy;
        }

        /** 同 token 内容不一致：明确冲突，不回放旧结果、不写新内容 */
        public boolean isConflict() {
            return conflict;
        }

        /** 已有首次成功结果且内容一致，可直接回放 */
        public boolean isDone() {
            return !acquired && !busy && !conflict;
        }

        /** 认领凭证：{@code markSuccess}/{@code release} 必须带上，否则无法证明"这一行由我认领"。 */
        public String claimId() {
            return claimId;
        }

        public Map<String, Object> data() {
            return new LinkedHashMap<>(data);
        }
    }
}
