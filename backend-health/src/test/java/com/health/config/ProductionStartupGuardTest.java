package com.health.config;

import org.junit.jupiter.api.Test;

import java.nio.file.Paths;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * 生产启动自检的判定逻辑测试（不启动 Spring）。
 *
 * 覆盖 docs/210 列出的四类 fail-fast 条件：
 * 相对数据库路径、ENV_MODE 非 prod、admin 演示口令、相对上传目录。
 */
class ProductionStartupGuardTest {

    private static final String ABS_DB =
            "jdbc:sqlite:" + Paths.get("data", "health.db").toAbsolutePath();
    private static final String ABS_UPLOAD =
            Paths.get("uploads").toAbsolutePath().toString();

    @Test
    void productionConfigWithAllChecksPassingHasNoViolations() {
        List<String> problems = ProductionStartupGuard.collectViolations(
                ABS_DB, ABS_UPLOAD, "prod", Boolean.FALSE);

        assertTrue(problems.isEmpty(), "不应有违规项，实际：" + problems);
    }

    @Test
    void fourRiskyValuesAreAllReported() {
        List<String> problems = ProductionStartupGuard.collectViolations(
                "jdbc:sqlite:./data/health.db", "./uploads", "dev", Boolean.TRUE);

        assertEquals(4, problems.size(), "实际：" + problems);
        assertTrue(problems.get(0).contains("HEALTH_DB_PATH"));
        assertTrue(problems.get(1).contains("ENV_MODE"));
        assertTrue(problems.get(2).contains("admin123"));
        assertTrue(problems.get(3).contains("UPLOAD_PATH"));
    }

    @Test
    void sqliteUrlQueryParametersDoNotBreakPathParsing() {
        List<String> problems = ProductionStartupGuard.collectViolations(
                ABS_DB + "?journal_mode=WAL&busy_timeout=5000", ABS_UPLOAD, "prod", Boolean.FALSE);

        assertTrue(problems.isEmpty(), "连接参数不应被当成路径，实际：" + problems);
    }

    @Test
    void memoryDatabaseIsRejected() {
        List<String> problems = ProductionStartupGuard.collectViolations(
                "jdbc:sqlite::memory:", ABS_UPLOAD, "prod", Boolean.FALSE);

        assertEquals(1, problems.size(), "实际：" + problems);
        assertTrue(problems.get(0).contains("内存数据库"));
    }

    @Test
    void unreadableAdminTableIsReportedInsteadOfPassing() {
        List<String> problems = ProductionStartupGuard.collectViolations(
                ABS_DB, ABS_UPLOAD, "prod", null);

        assertEquals(1, problems.size(), "实际：" + problems);
        assertTrue(problems.get(0).contains("无法校验 admin"));
    }

    @Test
    void blankUploadPathIsRejected() {
        List<String> problems = ProductionStartupGuard.collectViolations(
                ABS_DB, "  ", "prod", Boolean.FALSE);

        assertEquals(1, problems.size(), "实际：" + problems);
        assertTrue(problems.get(0).contains("upload.path"));
    }
}
