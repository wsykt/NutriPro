-- T04：营养报告逐项快照与记录摘要。
-- 生产库 ddl-auto=none，需由 run_migrations.py 登记为第 09 步后执行；
-- SQLite 不支持 ADD COLUMN IF NOT EXISTS，执行器用 PRAGMA table_info 做幂等判断。

ALTER TABLE nutrition_report ADD COLUMN snapshot_json TEXT;
ALTER TABLE nutrition_report ADD COLUMN record_digest VARCHAR(80);

-- 回填：旧报告没有逐项快照，保持 NULL，读取时标记 snapshot_state=unverifiable，
-- 不伪造历史输入。
