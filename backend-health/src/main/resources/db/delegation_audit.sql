-- 家属代管审计表（docs/308，2026-11-22）
-- 幂等：表/索引已存在时跳过。列迁移由 DataInitializer 或 migration 脚本负责。
CREATE TABLE IF NOT EXISTS delegation_audit (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    relation_id INTEGER NOT NULL,
    actor_id INTEGER NOT NULL,
    subject_id INTEGER,
    action VARCHAR(32) NOT NULL,
    decision VARCHAR(16) NOT NULL,
    reason VARCHAR(64),
    request_id VARCHAR(64),
    detail TEXT,
    created_at DATETIME NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_delegation_audit_relation
    ON delegation_audit(relation_id, audit_id);

CREATE INDEX IF NOT EXISTS idx_delegation_audit_actor
    ON delegation_audit(actor_id, audit_id);
