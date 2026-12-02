-- ============================================================
-- WP-08 口令变更审计
-- 说明：生产库 ddl-auto=none，需在部署新版本前手工执行本脚本。
--       幂等：重复执行不会报错。
-- 记录：docs/185-口令变更审计与线上核查-2026-11-13.md
-- ============================================================

CREATE TABLE IF NOT EXISTS password_audit_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id        INTEGER,
    actor_username  VARCHAR(64),
    target_user_id  INTEGER,
    target_username VARCHAR(64),
    success         INTEGER NOT NULL,
    reason_code     VARCHAR(64) NOT NULL,
    client_ip       VARCHAR(64),
    created_at      INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_pwd_audit_created ON password_audit_log(created_at);
CREATE INDEX IF NOT EXISTS idx_pwd_audit_target ON password_audit_log(target_username);
