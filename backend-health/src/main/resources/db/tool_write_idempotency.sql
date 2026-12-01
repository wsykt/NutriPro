-- ============================================================
-- WP-11 写回幂等表：启动时补建（幂等，可重复执行）
-- 记录：docs/191-写回幂等持久化-2026-11-13.md
--
-- 为什么建表也放在启动脚本：
--   1) 开发环境 ddl-auto=update 建出的表受 SQLite 方言限制，
--      @Index(unique = true) 会被 Hibernate 静默丢弃，去重会悄悄失效；
--   2) 生产 ddl-auto=none，若运维漏跑手工迁移，这里仍能补上（fail-closed 的兜底）。
--   与 db/migration/2026-11-13-wp11-tool-write-idempotency.sql 保持一致。
-- ============================================================

CREATE TABLE IF NOT EXISTS tool_write_idempotency (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER      NOT NULL,
    connector    VARCHAR(32)  NOT NULL,
    client_token VARCHAR(64)  NOT NULL,
    status       VARCHAR(16)  NOT NULL,
    result_json  TEXT,
    request_hash VARCHAR(64),
    claim_id     VARCHAR(64),
    created_at   INTEGER      NOT NULL,
    expires_at   INTEGER      NOT NULL
);

-- 同一用户 + 同一写端点 + 同一 token 只有一行：并发认领靠这条唯一索引裁决
CREATE UNIQUE INDEX IF NOT EXISTS uq_tool_write_idem
    ON tool_write_idempotency(user_id, connector, client_token);

-- 过期清理扫描
CREATE INDEX IF NOT EXISTS idx_tool_write_idem_expires
    ON tool_write_idempotency(expires_at);
