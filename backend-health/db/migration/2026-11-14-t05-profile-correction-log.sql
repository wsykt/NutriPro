-- 用户档案更正留痕（docs/228）
-- 生产 ddl-auto=none：执行本脚本后 profile_correction_log 才存在。
-- 幂等：可重复执行。
CREATE TABLE IF NOT EXISTS profile_correction_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL,
    actor_id        INTEGER NOT NULL,
    field           VARCHAR(32) NOT NULL,
    old_value       VARCHAR(64),
    new_value       VARCHAR(64) NOT NULL,
    source_text     VARCHAR(200),
    source_channel  VARCHAR(16) NOT NULL,
    conversation_id VARCHAR(64),
    turn_ref        VARCHAR(96),
    trace_id        VARCHAR(64),
    created_at      VARCHAR(40) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_profile_correction_user
    ON profile_correction_log(user_id, id);

CREATE INDEX IF NOT EXISTS idx_profile_correction_turn
    ON profile_correction_log(user_id, turn_ref, field);
