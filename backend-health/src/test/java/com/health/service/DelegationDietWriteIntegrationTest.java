package com.health.service;

import com.health.config.GlobalExceptionHandler;
import com.health.controller.DietController;
import com.health.dto.AddMealRequest;
import com.health.entity.DietItem;
import com.health.entity.DietMeal;
import com.health.entity.FamilyRelation;
import com.health.entity.User;
import com.health.repository.DietItemRepository;
import com.health.repository.DietMealRepository;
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
import org.springframework.context.annotation.Import;
import org.springframework.data.jpa.repository.config.EnableJpaRepositories;
import org.springframework.http.MediaType;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.Authentication;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.math.BigDecimal;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.Mockito.mock;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

/**
 * 代录落库验收（docs/333 SEC-02）：真实 SQLite + 真实 DelegationService/DietService，
 * 不是 mock —— 只证明"接口返回 200"不够，必须证明餐次真的写进了被监护人账上。
 *
 * <p>四个断言对应验收口径：代录成功 / 撤权立即 403 RELATION_REVOKED /
 * 无关账号与不存在同构 / 本人旧入口不受影响。</p>
 */
@DisplayName("代录真实落库（隔离 SQLite）")
class DelegationDietWriteIntegrationTest {

    @TempDir
    Path tempDir;

    @Test
    @DisplayName("代录写入被监护人 → 撤权 403 → 无关 404 同构 → 本人路径照常")
    void recordForWardThenRevocationBlocksAndSelfPathStays() throws Exception {
        String db = tempDir.resolve("delegation-diet.db").toAbsolutePath().toString();
        try (ConfigurableApplicationContext ctx = start(db)) {
            UserRepository users = ctx.getBean(UserRepository.class);
            User guardian = users.save(user("it-guardian"));
            User ward = users.save(user("it-ward"));
            User stranger = users.save(user("it-stranger"));
            Integer guardianId = guardian.getUserId();
            Integer wardId = ward.getUserId();
            Integer strangerId = stranger.getUserId();

            DelegationService delegation = ctx.getBean(DelegationService.class);
            FamilyRelation relation = delegation.createInvitation(
                    guardianId, ward.getUsername(), Arrays.asList("READ", "WRITE"),
                    LocalDateTime.now().minusMinutes(1), null);
            Integer relationId = relation.getRelationId();
            delegation.confirm(wardId, relationId);

            DietMealRepository mealRepo = ctx.getBean(DietMealRepository.class);
            DietItemRepository itemRepo = ctx.getBean(DietItemRepository.class);

            // 1) 代录：归属人必须来自关系行，且真实落库
            DietMeal saved = delegation.writeMeal(guardianId, relationId, meal("2026-12-01", "午餐"), "it-write");
            assertEquals(wardId, saved.getUserId(), "餐次必须落在被监护人身上");
            List<DietMeal> wardMeals = mealRepo.findByUserIdOrderByEatDateDesc(wardId);
            assertEquals(1, wardMeals.size(), "被监护人名下应恰有 1 餐");
            List<DietItem> items = itemRepo.findByMealId(saved.getMealId());
            assertEquals(1, items.size(), "明细也必须落库");
            assertEquals(0, mealRepo.findByUserIdOrderByEatDateDesc(guardianId).size(),
                    "代录不能同时写进监护人自己的账");

            // 2) 撤权立即失效：403 RELATION_REVOKED，且不新增任何餐次
            delegation.revoke(wardId, relationId);
            DelegationDeniedException revoked = assertThrows(DelegationDeniedException.class,
                    () -> delegation.writeMeal(guardianId, relationId, meal("2026-12-01", "晚餐"), "it-revoked"));
            assertEquals(403, revoked.getStatus().value());
            assertEquals("RELATION_REVOKED", revoked.getErrorCode());
            assertEquals(1, mealRepo.findByUserIdOrderByEatDateDesc(wardId).size(),
                    "撤权后的写入不能落库");

            // 3) 无关账号与不存在：同状态码、同错误码、同文案
            DelegationDeniedException foreign = assertThrows(DelegationDeniedException.class,
                    () -> delegation.context(strangerId, relationId, "it-foreign"));
            DelegationDeniedException missing = assertThrows(DelegationDeniedException.class,
                    () -> delegation.context(strangerId, relationId + 100000, "it-missing"));
            assertEquals(404, foreign.getStatus().value());
            assertEquals(foreign.getStatus(), missing.getStatus());
            assertEquals("DELEGATION_NOT_FOUND", foreign.getErrorCode());
            assertEquals(foreign.getErrorCode(), missing.getErrorCode());
            assertEquals(foreign.getMessage(), missing.getMessage());

            // 4) 本人旧入口不受影响：真实控制器 + 真实 DietService，不传 targetUserId
            DietService dietService = ctx.getBean(DietService.class);
            FamilyRelationService relationService = ctx.getBean(FamilyRelationService.class);
            MockMvc mvc = MockMvcBuilders.standaloneSetup(
                            new DietController(dietService, mock(DietMealWriteService.class), relationService))
                    .setControllerAdvice(new GlobalExceptionHandler())
                    .build();
            mvc.perform(post("/api/diet/add")
                            .principal(auth(guardianId))
                            .contentType(MediaType.APPLICATION_JSON)
                            .content("{\"eatDate\":\"2026-12-01\",\"mealType\":\"早餐\","
                                    + "\"items\":[{\"foodId\":3,\"eatWeight\":100}]}"))
                    .andExpect(status().isOk());
            List<DietMeal> ownMeals = mealRepo.findByUserIdOrderByEatDateDesc(guardianId);
            assertEquals(1, ownMeals.size(), "本人路径应正常写入自己的账");
            assertEquals(guardianId, ownMeals.get(0).getUserId());
            assertTrue(itemRepo.findByMealId(ownMeals.get(0).getMealId()).size() == 1);
        }
    }

    @SpringBootConfiguration
    @EnableAutoConfiguration
    @EntityScan("com.health.entity")
    @EnableJpaRepositories("com.health.repository")
    @Import({FamilyRelationService.class, DelegationAuditService.class,
            DelegationService.class, DietService.class})
    static class TestConfig {
    }

    private static ConfigurableApplicationContext start(String db) {
        // 命令行参数优先级最高：避免被 application.yml 的 ./data/health.db 覆盖后写进正式库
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

    private static AddMealRequest meal(String date, String type) {
        AddMealRequest request = new AddMealRequest();
        request.setEatDate(date);
        request.setMealType(type);
        AddMealRequest.MealItem item = new AddMealRequest.MealItem();
        item.setFoodId(3);
        item.setEatWeight(new BigDecimal("200"));
        request.setItems(Collections.singletonList(item));
        return request;
    }

    private static Authentication auth(Integer userId) {
        User user = new User();
        user.setUserId(userId);
        user.setUsername("it-user-" + userId);
        return new UsernamePasswordAuthenticationToken(user, null);
    }

    private static User user(String username) {
        User user = new User();
        user.setUsername(username);
        user.setPassword("it-test-password");
        user.setAge(30);
        user.setGender("女");
        user.setHeight(165.0);
        user.setWeight(55.0);
        return user;
    }
}
