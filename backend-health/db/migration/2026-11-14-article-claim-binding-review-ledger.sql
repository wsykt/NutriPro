-- ============================================================
-- 单篇内容闭环：论断-来源绑定证据 + 人工审核留痕（docs/212，2026-11-14）
--
-- 执行时机：
--   开发环境 application.yml 里 ddl-auto=update，JPA 启动时会自动建表/加列，
--   **本脚本可以不跑**。
--   生产环境 application-prod.yml 里 ddl-auto=none，必须手工执行本脚本。
--
-- 安全性：只做 ADD COLUMN（可空）与 CREATE TABLE IF NOT EXISTS，
--         不删列、不改类型、不动现有数据。幂等，可重复执行。
--
-- 为什么这两处不能靠"漏了也不报错"：
--   - article.evidence_json 缺失时，公开端逐段证据会静默为空，
--     读者看不到来源等级，也无法证伪；
--   - article_review_ledger 缺失时，发布闸门查不到人工签字会一律拒绝，
--     更糟的是如果代码走了兼容分支，可能让未经留痕的稿子上线。
--   因此两者都纳入 /api/health/ready 的必需列检查。
-- ============================================================

-- ------------------------------------------------------------------ 1. 公开端证据
-- 发布时由后端从候选 generationContext.claim_binding.public_evidence 投影而来，
-- 只保留"引用编号 + 来源等级 + 原文片段"，不含审核通过字样。
ALTER TABLE article ADD COLUMN evidence_json TEXT;

-- ------------------------------------------------------------------ 2. 审核留痕（只追加）
-- 一条记录 = 谁 / 何时 / 针对哪一版 / 逐段做了什么决定。
-- 不把审核结论折叠进候选表：候选表只留"最近一次"，无法回答被退回过几次。
CREATE TABLE IF NOT EXISTS article_review_ledger (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id        INTEGER,
    candidate_id      INTEGER,
    kind              VARCHAR(24) NOT NULL,   -- human_review / ai_precheck
    decision          VARCHAR(16),            -- approved / rejected；ai_precheck 必须为空
    reviewer          VARCHAR(128),
    reviewed_at       INTEGER,                -- 毫秒
    payload_hash      VARCHAR(64),            -- 审核针对的候选内容哈希
    granularity       VARCHAR(24),            -- note_only / per_paragraph
    note              TEXT,
    items_json        TEXT,                   -- 逐段决定 [{itemId, paragraphId, section, decision, comment}]
    ai_precheck_json  TEXT,                   -- AI 预审材料，仅作辅助
    schema_version    INTEGER
);

CREATE INDEX IF NOT EXISTS idx_review_ledger_candidate
    ON article_review_ledger (candidate_id, reviewed_at);
CREATE INDEX IF NOT EXISTS idx_review_ledger_article
    ON article_review_ledger (article_id, reviewed_at);

-- ------------------------------------------------------------------ 3. 校验
-- 执行后应满足：
--   a) article.evidence_json 列存在；
--   b) article_review_ledger 表存在且含 kind/decision/reviewer/reviewed_at/payload_hash/
--      granularity/items_json 七列；
--   c) 不存在"AI 预审被写成通过"的行（发布门禁按此过滤）。
--
-- 校验查询（手工执行）：
--
-- SELECT name FROM pragma_table_info('article') WHERE name = 'evidence_json';
--
-- SELECT name FROM pragma_table_info('article_review_ledger')
--  WHERE name IN ('kind','decision','reviewer','reviewed_at','payload_hash',
--                 'granularity','items_json');
--
-- -- 应返回 0 行：AI 预审不能有审核结论
-- SELECT id, kind, decision FROM article_review_ledger
--  WHERE kind = 'ai_precheck' AND decision IS NOT NULL;
