-- R04 跨服务恢复：生成产物补 trace_id（2026-11-14）
--
-- 背景（docs/215 + docs/execution-prompts/2026-11-14-followup/R04）：
--   Java 的补偿任务在后台线程回放 AI 结果，线程里没有用户请求的 MDC。
--   只有把首次调用时的 traceId 落到产物行上，回放时才能放回 MDC，
--   让 Java 与 Python 两侧的"首次调用"和"事后补偿"串成同一条链路。
--
-- 适用：
--   1) 生产 ddl-auto=none 且 database migration 未覆盖该列的库；
--   2) 开发库 ddl-auto=update 未成功 ALTER 的旧库（启动时 DataInitializer
--      也会用 PRAGMA 检查后自动补列）。
--
-- 幂等说明：SQLite 不支持 ADD COLUMN IF NOT EXISTS；执行器
-- （backend-health/db/migration/run_migrations.py step_13）会先用
-- PRAGMA table_info 判断，已存在则跳过。手工执行前请先确认列不存在。

ALTER TABLE article_generation_artifact ADD COLUMN trace_id VARCHAR(64);
