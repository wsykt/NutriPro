package com.health.controller;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.sql.Connection;
import java.sql.ResultSet;
import java.sql.Statement;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * 健康检查（P6 / O4：可定位故障）。
 *
 * 为什么需要
 * ----------
 * 服务挂了、数据库连不上、磁盘写满 —— 这些情况的共同点是：
 * **调用方只能看到"请求失败"**，分不清是自己写错了还是服务坏了。
 *
 * 一个能区分"服务活着但数据库不通"和"服务根本没起来"的端点，
 * 能把排查时间从半小时缩短到一分钟。
 *
 * 安全边界
 * --------
 * 这个端点**不需要认证**（否则服务挂了也查不了），所以：
 * - 只返回 UP / DOWN 与"缺哪一列"的标识符，**不返回异常堆栈、连接串、业务数据**
 * - 详细异常原因只写日志，不进响应体
 *
 * 设计取舍：为什么不引 spring-boot-starter-actuator
 * ------------------------------------------------
 * actuator 功能全，但会带出一堆额外端点（/env、/beans、/heapdump），
 * 每个都要单独考虑鉴权，配错的代价是直接泄露配置。
 * 这里只需要"活着吗 / 数据库通吗 / 迁移了吗 / 能写吗"，一个 Controller 就够。
 */
@RestController
@RequestMapping("/api/health")
public class HealthController {

    private static final Logger log = LoggerFactory.getLogger(HealthController.class);

    /**
     * /ready 要求存在的关键列（docs/210）。
     *
     * 为什么选这几列：它们是"部署后最容易漏做、漏了又不会立刻报错"的迁移：
     * - tool_write_idempotency.request_hash / claim_id：缺失时写回幂等退化为纯 token 比对，
     *   或租约被接管后旧执行者仍能改写新认领的行；
     * - nutrition_report 五列：缺失时营养报告无法追溯版本/摘要/覆盖率，快照也无法核对；
     * - diet_meal.revision：缺失时改/删餐次直接 500（docs/221）；
     * - food.basis_massg：旧迁移建成了 basis_mass_g，实体永远读不到。
     */
    private static final Map<String, List<String>> REQUIRED_COLUMNS = new LinkedHashMap<>();

    static {
        REQUIRED_COLUMNS.put("tool_write_idempotency",
                Arrays.asList("request_hash", "claim_id"));
        REQUIRED_COLUMNS.put("nutrition_report",
                Arrays.asList("calc_version", "food_data_digest", "coverage_json",
                        "snapshot_json", "record_digest"));
        REQUIRED_COLUMNS.put("food",
                Arrays.asList("basis_massg"));
        // 单篇内容闭环（docs/212）：漏迁移会让证据/留痕静默为空，
        // 比直接启动失败更危险，因此纳入就绪检查。
        REQUIRED_COLUMNS.put("article",
                Arrays.asList("evidence_json"));
        REQUIRED_COLUMNS.put("article_review_ledger",
                Arrays.asList("kind", "decision", "reviewer", "reviewed_at", "payload_hash",
                        "granularity", "items_json"));
        // docs/221：缺 revision 时改/删餐次会因缺列直接 500，属于"能接流量但不能改记录"，
        // 必须和迁移执行器同步列入就绪检查。
        REQUIRED_COLUMNS.put("diet_meal",
                Arrays.asList("revision"));
        // docs/141 / docs/174：文章生成产物落库与图表证据固定。缺表时
        // /api/articles/{id}/candidates/generate 与 /chart 端点首发即 500，
        // 与 article_review_ledger 同属"必须迁移到位才允许放流量"的链路。
        REQUIRED_COLUMNS.put("article_candidate",
                Arrays.asList("generation_id"));
        REQUIRED_COLUMNS.put("article_generation_artifact",
                Arrays.asList("generation_id", "article_id", "status", "payload_json", "updated_at"));
        REQUIRED_COLUMNS.put("chart_evidence",
                Arrays.asList("chart_id", "evidence_digest", "status"));
        REQUIRED_COLUMNS.put("article_candidate_chart_ref",
                Arrays.asList("candidate_id", "chart_id", "evidence_digest"));
    }

    private final JdbcTemplate jdbcTemplate;

    @Value("${spring.application.name:health-backend}")
    private String appName;

    public HealthController(JdbcTemplate jdbcTemplate) {
        this.jdbcTemplate = jdbcTemplate;
    }

    /**
     * 总体健康状态。
     *
     * 返回 200 + status=UP 或 status=DEGRADED。
     * 数据库不通时**仍返回 200**，但 status=DEGRADED —— 这样监控能拿到结构化信息，
     * 而不是只看到"5xx"。如果希望负载均衡摘掉这个实例，应该用 /ready。
     */
    @GetMapping
    public Map<String, Object> health() {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("app", appName);
        out.put("time", LocalDateTime.now().toString());

        boolean dbUp = checkDatabase();
        out.put("status", dbUp ? "UP" : "DEGRADED");
        out.put("db", dbUp ? "UP" : "DOWN");
        return out;
    }

    /**
     * 就绪检查：数据库不可用、迁移未完成或不可写时返回 503。
     *
     * 与 /health 的区别：
     * - /health 回答"进程活着吗"（活着就算 UP，哪怕数据库不通）
     * - /ready 回答"能接流量吗"（依赖不通 / schema 未迁移 / 只读都不该接）
     *
     * 2026-11-14 加固：此前只执行 SELECT 1，未迁移的库也会返回 200；
     * 现在额外校验关键表/列，并用 BEGIN IMMEDIATE 探测写锁能力。
     * 负载均衡和 K8s readinessProbe 应该用这个。
     */
    @GetMapping("/ready")
    public ResponseEntity<Map<String, Object>> ready() {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("app", appName);
        out.put("time", LocalDateTime.now().toString());

        boolean dbUp = checkDatabase();
        List<String> missing = dbUp ? missingColumns() : new ArrayList<>();
        boolean schemaOk = dbUp && missing.isEmpty();
        boolean writable = schemaOk && checkWritable();

        out.put("db", dbUp ? "UP" : "DOWN");
        out.put("schema", schemaOk ? "UP" : "DOWN");
        out.put("writable", writable ? "UP" : "DOWN");
        if (!missing.isEmpty()) {
            // 只返回标识符，不返回异常与连接信息
            out.put("missing", missing);
        }
        boolean ready = dbUp && schemaOk && writable;
        out.put("ready", ready);
        return ready ? ResponseEntity.ok(out) : ResponseEntity.status(503).body(out);
    }

    /**
     * 只做一次最轻的连通性探测。
     *
     * 为什么用 `SELECT 1` 而不是查业务表：
     * - 业务表可能很大，健康检查不该有成本
     * - 业务表被删/改名时，连通性本身仍然正常，结构问题交给 /ready 的 schema 检查
     */
    private boolean checkDatabase() {
        try {
            Integer one = jdbcTemplate.queryForObject("SELECT 1", Integer.class);
            return one != null && one == 1;
        } catch (Exception e) {
            // 详细原因只进日志，不进响应体（可能含连接串、驱动信息）
            log.warn("健康检查：数据库不可用 - {}", e.getMessage());
            return false;
        }
    }

    /**
     * 校验关键表与列是否存在。
     *
     * SQLite 的 `PRAGMA table_info(不存在的表)` 返回空结果而不是报错，
     * 所以"列集合为空"就等价于"表不存在"。
     */
    private List<String> missingColumns() {
        List<String> missing = new ArrayList<>();
        for (Map.Entry<String, List<String>> entry : REQUIRED_COLUMNS.entrySet()) {
            Set<String> columns = tableColumns(entry.getKey());
            if (columns.isEmpty()) {
                missing.add(entry.getKey() + ".<table-missing>");
                continue;
            }
            for (String column : entry.getValue()) {
                if (!columns.contains(column)) {
                    missing.add(entry.getKey() + "." + column);
                }
            }
        }
        return missing;
    }

    private Set<String> tableColumns(String table) {
        Set<String> columns = new HashSet<>();
        try {
            jdbcTemplate.query("PRAGMA table_info(" + table + ")", (ResultSet rs) -> {
                columns.add(rs.getString("name").toLowerCase());
            });
        } catch (Exception e) {
            log.warn("就绪检查：读取表结构失败 table={} - {}", table, e.getMessage());
        }
        return columns;
    }

    /**
     * 写能力探测：用 BEGIN IMMEDIATE 拿一次写锁后立刻回滚。
     *
     * 为什么不用"建临时表/插一行再删"：临时表不碰主库文件，证明不了主库可写；
     * 插业务行会改数据。BEGIN IMMEDIATE 只申请 RESERVED 锁，不写任何行，
     * 只读挂载、磁盘满、库被独占时都会失败。
     */
    private boolean checkWritable() {
        try (Connection conn = jdbcTemplate.getDataSource().getConnection();
             Statement st = conn.createStatement()) {
            st.execute("BEGIN IMMEDIATE");
            st.execute("ROLLBACK");
            return true;
        } catch (Exception e) {
            log.warn("就绪检查：数据库不可写 - {}", e.getMessage());
            return false;
        }
    }
}
