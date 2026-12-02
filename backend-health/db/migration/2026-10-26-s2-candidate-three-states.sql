-- S2.1 审核与发布三态拆分：article_candidate 增加三个维度字段
--
-- 背景：原来一个 status 字段装了三件事（技术检查结果、专业审核结论、发布状态），
-- 导致「技术检查失败」和「人工驳回」都写 rejected，事后无法区分；
-- 更严重的是审核动作把 gateStatus==published 当作放行前提，让分数偏低的稿子
-- 反而过不了审。契约见 S2.1-审核发布契约-2026-10-26.md。
--
-- 执行时机：
--   开发环境 application.yml 里 ddl-auto=update，JPA 启动时会自动加列，
--   **本脚本可以不跑**。
--   生产环境 application-prod.yml 里 ddl-auto=none，必须手工执行本脚本。
--
-- 安全性：只做 ADD COLUMN（可空），不删列、不改类型、不动现有数据。
-- 旧 status 列保留作为回滚窗口，等读路径全部切到新字段后再考虑移除。

-- ------------------------------------------------------------------ 1. 加列
ALTER TABLE article_candidate ADD COLUMN technical_status TEXT;
ALTER TABLE article_candidate ADD COLUMN review_status TEXT;
ALTER TABLE article_candidate ADD COLUMN publish_status TEXT;

-- 发布动作需要记录的两个字段（D 块）
ALTER TABLE article_candidate ADD COLUMN publish_at INTEGER;          -- 发布时刻，毫秒
ALTER TABLE article_candidate ADD COLUMN previous_article_json TEXT;  -- 发布时被覆盖的旧文章快照

-- 内容版本与审核绑定（T3）
-- article 侧：CAS 与"审核针对哪一版"的基础
ALTER TABLE article ADD COLUMN content_revision INTEGER DEFAULT 0;
ALTER TABLE article ADD COLUMN content_hash TEXT;

-- article_candidate 侧：冻结生成基线 + 绑定审核对象
ALTER TABLE article_candidate ADD COLUMN base_article_revision INTEGER;  -- 生成时读到的原稿版本
ALTER TABLE article_candidate ADD COLUMN base_article_hash TEXT;
ALTER TABLE article_candidate ADD COLUMN candidate_payload_hash TEXT;    -- 候选内容自身哈希
ALTER TABLE article_candidate ADD COLUMN reviewed_payload_hash TEXT;     -- 审核时绑定的内容哈希

-- ------------------------------------------------------------------ 2. 回填
-- 当前库中 article_candidate 表不存在（候选功能尚未在真实数据上跑过），
-- 所以回填段执行时通常影响 0 行。以下语句保留，供已存在历史候选的环境使用。

-- 2.1 发布状态：候选天然是草稿
UPDATE article_candidate
   SET publish_status = 'draft'
 WHERE publish_status IS NULL;

-- 2.2 审核状态：**历史 reviewed 一律回落到 pending（待复核）**
--
-- 注意：这里刻意**不**把旧的 reviewed 映射成 approved。
-- reviewed 只表示"有人点过看过"，没有绑定审核对象的哈希、没有证据版本，
-- 拿它当"专业审核通过"是无证据迁移 —— T1 明确禁止。
-- 这些条目需要重新审核一次，宁可多审一遍，也不能让未经真正审核的内容带着
-- approved 标记上线。
UPDATE article_candidate
   SET review_status = 'pending'
 WHERE review_status IS NULL;

-- 2.3 技术状态：从 report_json 的 gateStatus 推断，**仅作为历史展示**
--     注意：新代码不再用 gateStatus 推导任何权限（T1 要求），
--     这里回填只是为了让历史数据有个可读的初始值。
--     published      → passed（技术全过且分数够）
--     pending_review → passed（低分或有提醒，但技术检查本身跑通了）
--     rejected + 无审核人 → failed（自动闸门拦下）
--     rejected + 有审核人 → passed（人工驳回，技术其实可能过了）
--     其余（报告缺失/格式异常）→ error
UPDATE article_candidate
   SET technical_status = CASE
         WHEN report_json LIKE '%"gateStatus":"published"%'      THEN 'passed'
         WHEN report_json LIKE '%"gateStatus":"pending_review"%' THEN 'passed'
         WHEN report_json LIKE '%"gateStatus":"rejected"%'
              AND (reviewed_by IS NULL OR TRIM(reviewed_by) = '') THEN 'failed'
         WHEN report_json LIKE '%"gateStatus":"rejected"%'        THEN 'passed'
         ELSE 'error'
       END
 WHERE technical_status IS NULL;

-- 2.4 给需要复核的历史条目留下痕迹
UPDATE article_candidate
   SET review_note = COALESCE(review_note, '') || '〔迁移说明：历史审核记录未绑定审核对象哈希，已置为待复核〕'
 WHERE status = 'reviewed'
   AND (review_note IS NULL OR review_note NOT LIKE '%迁移说明%');

-- 2.5 为现有文章建立内容基线
--     历史文章没有 content_revision/content_hash，先统一置为第 1 版。
--     哈希无法在 SQL 里算（规范化投影 + SHA-256），留空即可：
--     下一次任何写入口触发 ContentHash.touch 时会自动补齐并递增。
UPDATE article SET content_revision = 1 WHERE content_revision IS NULL;
-- 注意：这里**不**根据字段为空去改 status —— 不得因字段为空自动批准或撤销既有正式文章。

-- 2.6 历史候选的基线无法还原（生成时没记版本），置空表示"未知基线"
--     新代码在 base_article_revision 为 NULL 时跳过 CAS 校验，
--     不会因此误拦，但也就享受不到这层保护 —— 这是历史数据的固有代价。

-- ------------------------------------------------------------------ 3. 发布记录表（T5）
-- 只追加的事件流：每次发布、每次回滚插入一条，永不修改、永不删除。
-- 是"这篇文章被谁在什么时候改成什么"的唯一事实来源，也是回滚的依据。
CREATE TABLE IF NOT EXISTS article_publication (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id        INTEGER NOT NULL,
    candidate_id      INTEGER,            -- 回滚记录为空（回滚不来自候选）
    from_revision     INTEGER,
    to_revision       INTEGER,
    before_snapshot   TEXT,               -- 发布前内容快照，回滚靠它还原
    after_snapshot    TEXT,               -- 发布后内容快照，留档对比用
    before_hash       TEXT,
    after_hash        TEXT,
    review_reference  TEXT,               -- 审核人@审核内容哈希，仅作追溯展示
    publisher_id      TEXT,
    published_at      INTEGER,
    idempotency_key   TEXT,               -- 唯一索引：同键重发不会二次发布
    request_hash      TEXT,               -- 请求摘要：同键不同请求要拒绝
    rollback_of       INTEGER,            -- 回滚时指向被回滚的发布记录
    rollback_reason   TEXT,
    event_type        TEXT                -- PUBLISH / ROLLBACK
);

CREATE INDEX IF NOT EXISTS idx_pub_article ON article_publication (article_id);
-- SQLite 的唯一索引允许多个 NULL，所以未传幂等键的历史记录不会互相冲突
CREATE UNIQUE INDEX IF NOT EXISTS idx_pub_idem ON article_publication (idempotency_key);

-- ------------------------------------------------------------------ 3. 校验
-- 执行后应满足：
--   a) 三列都存在
--   b) 没有任何一行三列仍为 NULL
--   c) 不存在 technical_status='failed' 却 review_status='approved' 的行
--      （技术没过就不可能被批准，这是契约里的非法组合）
--
-- 校验查询（手工执行，应返回 0 行）：
--
-- SELECT id, status, technical_status, review_status, publish_status
--   FROM article_candidate
--  WHERE technical_status IS NULL
--     OR review_status IS NULL
--     OR publish_status IS NULL
--     OR (technical_status IN ('failed','error') AND review_status = 'approved');
