-- Existing article_candidate tables created BEFORE the review fields only.
-- Do not run after the updated fresh-install migration (duplicate columns).
ALTER TABLE article_candidate ADD COLUMN version BIGINT NOT NULL DEFAULT 0;
ALTER TABLE article_candidate ADD COLUMN reviewed_by VARCHAR(255);
ALTER TABLE article_candidate ADD COLUMN reviewed_at BIGINT;
ALTER TABLE article_candidate ADD COLUMN review_note TEXT;
