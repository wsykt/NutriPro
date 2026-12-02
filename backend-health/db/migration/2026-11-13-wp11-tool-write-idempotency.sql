-- ============================================================
-- WP-11 写回幂等表（饮食 / 运动写回的持久化去重）
-- 说明：生产库 ddl-auto=none，需在部署新版本前手工执行本脚本；
--       开发库 ddl-auto=update 会按实体自动建表，不必执行。
--       幂等：CREATE TABLE/INDEX IF NOT EXISTS，重复执行不报错、不丢数据。
--       内容与 src/main/resources/db/tool_write_idempotency.sql（启动时补建）保持一致。
-- 记录：docs/191-写回幂等持久化-2026-11-13.md
--       docs/198-幂等内容指纹与迁移就绪-2026-11-14.md（request_hash）
--
-- 升级说明（表已由旧版本建出来的库）：
--   旧表没有 request_hash / claim_id 列，CREATE TABLE IF NOT EXISTS 不会补列。
--   请先执行一次（只执行一次）：
--     ALTER TABLE tool_write_idempotency ADD COLUMN request_hash VARCHAR(64);
--     ALTER TABLE tool_write_idempotency ADD COLUMN claim_id VARCHAR(64);
--   应用启动时 DataInitializer 也会做同样的补列检查，脚本路径与启动路径都能收敛。
--   历史 IN_PROGRESS 行的 claim_id 为 NULL：升级后它们无法被任何执行者标记成功，
--   只会按租约过期被回收（宁可让重启瞬间的那一笔失败重试，也不让迟到者提交）。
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
