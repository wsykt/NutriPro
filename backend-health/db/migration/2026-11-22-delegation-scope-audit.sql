-- 家属代管：授权范围 / 生效期 / 授权与撤销证据 + 操作审计（docs/308，2026-11-22）
--
-- 注意：SQLite 不支持 ADD COLUMN IF NOT EXISTS。生产执行请优先使用
--   python backend-health/db/migration/run_migrations.py --db <path> --check
--   python backend-health/db/migration/run_migrations.py --db <path> --backup <path>
-- 由执行器先查 PRAGMA 再补列；本文件仅供人工核对/单步执行。
--
-- 回填口径：
--   1. 历史行没有 scope，按旧的全量范围回填，避免升级后突然降权；
--   2. confirmed 行没有 authorized_at/authorized_by/effective_from 时，
--      用 created_at 与 ward_id 回填 —— 这是能从既有数据推出的最保守事实；
--   3. 历史 rejected 行没有可靠的撤销时间，保持 NULL，不猜测、不伪造。

ALTER TABLE family_relation ADD COLUMN scope VARCHAR(255);
ALTER TABLE family_relation ADD COLUMN effective_from DATETIME;
ALTER TABLE family_relation ADD COLUMN effective_until DATETIME;
ALTER TABLE family_relation ADD COLUMN authorized_at DATETIME;
ALTER TABLE family_relation ADD COLUMN authorized_by INTEGER;
ALTER TABLE family_relation ADD COLUMN revoked_at DATETIME;
ALTER TABLE family_relation ADD COLUMN revoked_by INTEGER;

UPDATE family_relation
SET scope = 'READ,WRITE,UPDATE,DELETE,EXPORT'
WHERE scope IS NULL OR TRIM(scope) = '';

UPDATE family_relation
SET authorized_at = created_at
WHERE status = 'confirmed' AND authorized_at IS NULL;

UPDATE family_relation
SET authorized_by = ward_id
WHERE status = 'confirmed' AND authorized_by IS NULL;

UPDATE family_relation
SET effective_from = created_at
WHERE status = 'confirmed' AND effective_from IS NULL;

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
