package com.health.controller;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;

import java.nio.file.Path;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * /ready 深检测试：未迁移库必须 503，迁移完整且可写才 200。
 *
 * 用临时 SQLite 文件而不是 :memory:，因为 DriverManagerDataSource 每次
 * getConnection() 都会新建连接，:memory: 下 schema 不共享。
 */
class HealthControllerTest {

    @TempDir
    Path tempDir;

    private JdbcTemplate jdbc;
    private HealthController controller;

    @BeforeEach
    void setUp() {
        DriverManagerDataSource ds = new DriverManagerDataSource(
                "jdbc:sqlite:" + tempDir.resolve("ready-test.db"));
        jdbc = new JdbcTemplate(ds);
        controller = new HealthController(jdbc);
    }

    @Test
    void readyReturns200WhenSchemaMigratedAndWritable() {
        createMigratedSchema();

        ResponseEntity<Map<String, Object>> response = controller.ready();

        assertEquals(200, response.getStatusCodeValue(), "响应：" + response.getBody());
        assertEquals(Boolean.TRUE, response.getBody().get("ready"));
        assertEquals("UP", response.getBody().get("schema"));
        assertEquals("UP", response.getBody().get("writable"));
    }

    @Test
    void readyReturns503WhenNutritionReportColumnMissing() {
        createMigratedSchema();
        jdbc.execute("ALTER TABLE nutrition_report DROP COLUMN coverage_json");

        ResponseEntity<Map<String, Object>> response = controller.ready();

        assertEquals(503, response.getStatusCodeValue());
        assertEquals(Boolean.FALSE, response.getBody().get("ready"));
        assertEquals("DOWN", response.getBody().get("schema"));
        assertTrue(((List<?>) response.getBody().get("missing"))
                .contains("nutrition_report.coverage_json"));
    }

    @Test
    void readyReturns503WhenIdempotencyTableMissing() {
        createMigratedSchema();
        jdbc.execute("DROP TABLE tool_write_idempotency");

        ResponseEntity<Map<String, Object>> response = controller.ready();

        assertEquals(503, response.getStatusCodeValue());
        assertTrue(((List<?>) response.getBody().get("missing"))
                .contains("tool_write_idempotency.<table-missing>"));
    }

    private void createMigratedSchema() {
        jdbc.execute("CREATE TABLE tool_write_idempotency ("
                + "id INTEGER PRIMARY KEY AUTOINCREMENT, request_hash VARCHAR(64), claim_id VARCHAR(64))");
        jdbc.execute("CREATE TABLE nutrition_report ("
                + "id INTEGER PRIMARY KEY AUTOINCREMENT, calc_version VARCHAR(32), "
                + "food_data_digest VARCHAR(64), coverage_json TEXT, "
                + "snapshot_json TEXT, record_digest VARCHAR(80))");
        jdbc.execute("CREATE TABLE food ("
                + "id INTEGER PRIMARY KEY AUTOINCREMENT, basis_massg DECIMAL(10,2))");
        // 单篇内容闭环（docs/212）：公开端证据与人工审核留痕也必须迁移到位。
        jdbc.execute("CREATE TABLE article ("
                + "id INTEGER PRIMARY KEY AUTOINCREMENT, evidence_json TEXT)");
        jdbc.execute("CREATE TABLE article_review_ledger ("
                + "id INTEGER PRIMARY KEY AUTOINCREMENT, kind VARCHAR(24) NOT NULL, "
                + "decision VARCHAR(16), reviewer VARCHAR(128), reviewed_at INTEGER, "
                + "payload_hash VARCHAR(64), granularity VARCHAR(24), items_json TEXT)");
        // docs/221：饮食改/删依赖 @Version revision。
        jdbc.execute("CREATE TABLE diet_meal ("
                + "id INTEGER PRIMARY KEY AUTOINCREMENT, revision BIGINT)");
        // docs/141 / docs/174：文章生成产物与图表证据链。
        jdbc.execute("CREATE TABLE article_candidate ("
                + "id INTEGER PRIMARY KEY AUTOINCREMENT, generation_id VARCHAR(64))");
        jdbc.execute("CREATE TABLE article_generation_artifact ("
                + "id INTEGER PRIMARY KEY AUTOINCREMENT, generation_id VARCHAR(64), "
                + "article_id INTEGER, status VARCHAR(32), payload_json TEXT, updated_at BIGINT)");
        jdbc.execute("CREATE TABLE chart_evidence ("
                + "id INTEGER PRIMARY KEY AUTOINCREMENT, chart_id VARCHAR(64), "
                + "evidence_digest VARCHAR(64), status VARCHAR(16))");
        jdbc.execute("CREATE TABLE article_candidate_chart_ref ("
                + "id INTEGER PRIMARY KEY AUTOINCREMENT, candidate_id INTEGER, "
                + "chart_id VARCHAR(64), evidence_digest VARCHAR(64))");
    }
}
