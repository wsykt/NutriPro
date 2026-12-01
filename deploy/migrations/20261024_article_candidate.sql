-- SQLite migration. Back up the business DB before applying in production.
-- Development uses Hibernate ddl-auto=update; production defaults to none.
CREATE TABLE IF NOT EXISTS article_candidate (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id INTEGER NOT NULL,
    status VARCHAR(32) NOT NULL,
    quality_score INTEGER,
    created_at BIGINT NOT NULL,
    original_json TEXT NOT NULL,
    candidate_json TEXT NOT NULL,
    report_json TEXT NOT NULL,
    version BIGINT NOT NULL DEFAULT 0,
    reviewed_by VARCHAR(255),
    reviewed_at BIGINT,
    review_note TEXT
);
CREATE INDEX IF NOT EXISTS idx_article_candidate_article_created
    ON article_candidate(article_id, created_at);
