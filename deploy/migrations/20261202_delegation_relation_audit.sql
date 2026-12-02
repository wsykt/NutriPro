-- SQLite migration: 家属代管审计表与关系表查询索引（docs/308、docs/333 SEC-04/05）
-- 生产（ddl-auto=none）先备份业务库，再执行本脚本。
-- 幂等：表/索引均使用 IF NOT EXISTS，可重复执行。
--
-- family_relation 的授权列（scope/effective_from/effective_until/authorized_*）
-- 由 DataInitializer.applyDelegationSchema() 在每次启动时逐列检查后补齐
-- （PRAGMA table_info），这里不重复 ALTER，避免"列已存在"时报错。
-- 本脚本只负责审计表与代管判定/撤销常用的查询索引。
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

-- 按时间回溯"谁在什么时候撤销/代录"的审计查询。
CREATE INDEX IF NOT EXISTS idx_delegation_audit_created
    ON delegation_audit(created_at);

-- 撤销/确认后按当事人 + 状态取关系行（旧 targetUserId 入口与撤权判定共用）。
CREATE INDEX IF NOT EXISTS idx_family_relation_guardian_status
    ON family_relation(guardian_id, status);

CREATE INDEX IF NOT EXISTS idx_family_relation_ward_status
    ON family_relation(ward_id, status);
