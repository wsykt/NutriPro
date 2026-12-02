-- T8 / 契约 C02：食物口径证据字段
--
-- 背景：food 表此前 17 列里**完全没有**口径信息，1149 条食物的生熟口径全部未知。
-- C02 要求「来源未证明每 100g 可食部时不能强填该口径」，
-- 所以这里**只加列、不填值** —— 默认 unknown，等有证据再逐条确认。
--
-- 为什么不批量填 "raw"：
--   给 1149 条食物编一个"生重"，等于制造假的统一。
--   而这类错误最难发现：用户不会察觉、系统不会报错，但所有营养汇总全错。
--
-- 适用：SQLite / MySQL（数据类型按需调整）
-- 幂等：列已存在时会报错，执行前请确认。

ALTER TABLE food ADD COLUMN food_state TEXT DEFAULT 'unknown';
ALTER TABLE food ADD COLUMN preparation_method TEXT;
ALTER TABLE food ADD COLUMN basis_mass_g DECIMAL(10,2);
ALTER TABLE food ADD COLUMN edible_basis INTEGER;
ALTER TABLE food ADD COLUMN source_version TEXT;
ALTER TABLE food ADD COLUMN basis_review_status TEXT DEFAULT 'pending';

-- 回填：已存在的 1149 条全部标为"未知"，而不是留 NULL。
-- NULL 和 "unknown" 的区别：NULL 容易被当成"还没迁移"，unknown 是明确的事实陈述。
UPDATE food SET food_state = 'unknown' WHERE food_state IS NULL;
UPDATE food SET basis_review_status = 'pending' WHERE basis_review_status IS NULL;

-- 便于排查：按口径状态统计
-- SELECT food_state, basis_review_status, COUNT(*) FROM food GROUP BY 1, 2;
