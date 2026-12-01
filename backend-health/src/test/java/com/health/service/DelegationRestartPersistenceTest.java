package com.health.service;

import com.health.entity.DelegationAuditLog;
import com.health.entity.FamilyRelation;
import com.health.entity.User;
import com.health.repository.UserRepository;
import com.health.security.DelegationDeniedException;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.boot.SpringBootConfiguration;
import org.springframework.boot.WebApplicationType;
import org.springframework.boot.autoconfigure.EnableAutoConfiguration;
import org.springframework.boot.autoconfigure.domain.EntityScan;
import org.springframework.boot.builder.SpringApplicationBuilder;
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Import;
import org.springframework.data.jpa.repository.config.EnableJpaRepositories;

import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.Arrays;
import java.util.List;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * 重启后的状态保持：关系、授权证据、撤销状态与审计都在 SQLite 文件里，
 * 不依赖内存。
 */
class DelegationRestartPersistenceTest {

    @TempDir
    Path tempDir;

    @Test
    @DisplayName("隔离 SQLite：重启后关系/撤销/审计仍可判定与追溯")
    void relationAndAuditSurviveRestart() {
        String db = tempDir.resolve("delegation-restart.db").toAbsolutePath().toString();

        Integer guardianId;
        Integer wardId;
        Integer relationId;
        ConfigurableApplicationContext first = start(db);
        try {
            UserRepository users = first.getBean(UserRepository.class);
            User guardian = users.save(user("restart-guardian"));
            User ward = users.save(user("restart-ward"));
            guardianId = guardian.getUserId();
            wardId = ward.getUserId();

            DelegationService delegation = first.getBean(DelegationService.class);
            FamilyRelation relation = delegation.createInvitation(
                    guardianId, ward.getUsername(), Arrays.asList("READ", "WRITE"),
                    LocalDateTime.now().minusMinutes(1), null);
            relationId = relation.getRelationId();
            delegation.confirm(wardId, relationId);

            Map<String, Object> data = delegation.context(guardianId, relationId, "restart-1");
            assertEquals(wardId, data.get("subjectId"));

            delegation.revoke(wardId, relationId);
            DelegationDeniedException revoked = assertThrows(DelegationDeniedException.class,
                    () -> delegation.context(guardianId, relationId, "restart-2"));
            assertEquals("RELATION_REVOKED", revoked.getErrorCode());
        } finally {
            first.close();
        }

        ConfigurableApplicationContext second = start(db);
        try {
            DelegationService delegation = second.getBean(DelegationService.class);

            // 重启后撤销状态仍然是撤销：不能用"进程重启"绕过
            DelegationDeniedException revoked = assertThrows(DelegationDeniedException.class,
                    () -> delegation.context(guardianId, relationId, "restart-3"));
            assertEquals("RELATION_REVOKED", revoked.getErrorCode());

            // 审计链仍在：邀请、确认、读取、撤销
            List<DelegationAuditLog> logs = delegation.listAudit(wardId, relationId);
            assertTrue(logs.size() >= 4, "至少应有邀请/确认/读取/撤销四条审计，实际=" + logs.size());
            assertTrue(logs.stream().anyMatch(l -> "RELATION_INVITED".equals(l.getAction())));
            assertTrue(logs.stream().anyMatch(l -> "RELATION_CONFIRMED".equals(l.getAction())));
            assertTrue(logs.stream().anyMatch(l -> "READ".equals(l.getAction())
                    && "ALLOW".equals(l.getDecision())));
            assertTrue(logs.stream().anyMatch(l -> "RELATION_REVOKED".equals(l.getAction())));
        } finally {
            second.close();
        }
    }

    /**
     * 最小上下文：只加载实体、仓库与代管相关服务，避免测试 classpath 上的
     * 其他 @SpringBootConfiguration 被组件扫描进来。
     */
    @SpringBootConfiguration
    @EnableAutoConfiguration
    @EntityScan("com.health.entity")
    @EnableJpaRepositories("com.health.repository")
    @Import({FamilyRelationService.class, DelegationAuditService.class, DelegationService.class})
    static class TestConfig {
        @Bean
        DietService dietService() {
            return org.mockito.Mockito.mock(DietService.class);
        }
    }

    private static ConfigurableApplicationContext start(String db) {
        // 必须用命令行参数（run(args)）而不是 .properties(...)：
        // SpringApplicationBuilder.properties() 是"默认属性"，优先级低于
        // classpath 的 application.yml，会被其中的 jdbc:sqlite:./data/health.db
        // 覆盖 —— 测试就会写进正式库（本轮已实际踩到）。命令行参数优先级最高。
        return new SpringApplicationBuilder(TestConfig.class)
                .web(WebApplicationType.NONE)
                .run(
                        "--spring.datasource.url=jdbc:sqlite:" + db,
                        "--spring.datasource.driver-class-name=org.sqlite.JDBC",
                        "--spring.jpa.database-platform=org.sqlite.hibernate.dialect.SQLiteDialect",
                        "--spring.jpa.hibernate.ddl-auto=update",
                        "--server.port=0",
                        "--app.demo-seed=false",
                        "--logging.level.root=WARN",
                        "--logging.level.com.health=WARN");
    }

    private static User user(String username) {
        User user = new User();
        user.setUsername(username);
        user.setPassword("restart-test-password");
        user.setAge(30);
        user.setGender("女");
        user.setHeight(165.0);
        user.setWeight(55.0);
        return user;
    }
}
