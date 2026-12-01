package com.health.controller;

import com.health.entity.DietItem;
import com.health.entity.DietMeal;
import com.health.entity.Food;
import com.health.repository.DietItemRepository;
import com.health.repository.DietMealRepository;
import com.health.repository.ExerciseRecordRepository;
import com.health.repository.FoodRepository;
import com.health.repository.UserRepository;
import com.health.security.SubjectAccessService;
import com.health.service.ProfileCorrectionService;
import com.health.service.ToolWriteIdempotencyStore;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.Mockito;
import org.sqlite.SQLiteConfig;
import org.sqlite.SQLiteDataSource;
import org.springframework.core.io.FileSystemResource;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.init.ScriptUtils;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.when;

/**
 * 批量饮食写回的事务边界验证（docs/194 缺口 1）。
 *
 * <p>要回答的问题只有一个：<b>第 2 条明细保存失败时，第 1 条会不会留在库里？</b>
 * 这里用真实 SQLite + 真实 {@link DataSourceTransactionManager}：仓库替身的
 * {@code save} 直接往真实表里 INSERT（与事务共用同一条连接），第 2 次 save 抛错，
 * 断言三张表都是 0 行——包括幂等认领行（失败不缓存，可重试）。</p>
 *
 * <p>随后用<b>同一个 clientToken</b> 重试：应正常写入 1 个餐次 + 2 条明细；
 * 再提交一次：应回放首次成功结果（{@code deduplicated=true}）且不重复落库。
 * 这钉住"改事务没有改变幂等语义"。</p>
 */
@DisplayName("批量饮食写回：整批事务与幂等")
class DietBatchTransactionTest {

    private static final Path MIGRATION =
            Paths.get("db", "migration", "2026-11-13-wp11-tool-write-idempotency.sql");

    private Path tempDir;
    private SQLiteDataSource dataSource;
    private JdbcTemplate jdbc;
    private ToolWriteIdempotencyStore store;
    private InternalWriteToolsController controller;

    /** 第几条明细保存时抛错（1 起）；0 表示不注入失败。 */
    private final java.util.concurrent.atomic.AtomicInteger failOnItem = new java.util.concurrent.atomic.AtomicInteger();
    private final java.util.concurrent.atomic.AtomicInteger itemSaveCount = new java.util.concurrent.atomic.AtomicInteger();

    @BeforeEach
    void setUp() throws Exception {
        assertTrue(Files.exists(MIGRATION), "找不到迁移脚本: " + MIGRATION.toAbsolutePath());
        tempDir = Files.createTempDirectory("diet-batch-tx-");
        dataSource = newDataSource(tempDir.resolve("health.db"));
        try (Connection conn = dataSource.getConnection()) {
            ScriptUtils.executeSqlScript(conn, new FileSystemResource(MIGRATION));
        }
        jdbc = new JdbcTemplate(dataSource);
        jdbc.execute("CREATE TABLE diet_meal ("
                + "meal_id INTEGER PRIMARY KEY AUTOINCREMENT,"
                + "user_id INTEGER NOT NULL,"
                + "eat_date TEXT NOT NULL,"
                + "meal_type TEXT NOT NULL,"
                + "remark TEXT)");
        jdbc.execute("CREATE TABLE diet_item ("
                + "item_id INTEGER PRIMARY KEY AUTOINCREMENT,"
                + "meal_id INTEGER NOT NULL,"
                + "food_id INTEGER NOT NULL,"
                + "eat_weight REAL NOT NULL)");
        store = new ToolWriteIdempotencyStore(jdbc);

        UserRepository userRepository = Mockito.mock(UserRepository.class);
        DietMealRepository dietMealRepository = Mockito.mock(DietMealRepository.class);
        DietItemRepository dietItemRepository = Mockito.mock(DietItemRepository.class);
        FoodRepository foodRepository = Mockito.mock(FoodRepository.class);

        when(userRepository.existsById(7)).thenReturn(true);
        when(dietMealRepository.save(any(DietMeal.class))).thenAnswer(inv -> {
            DietMeal meal = inv.getArgument(0);
            jdbc.update("INSERT INTO diet_meal (user_id, eat_date, meal_type, remark) VALUES (?, ?, ?, ?)",
                    meal.getUserId(), meal.getEatDate(), meal.getMealType(), meal.getRemark());
            meal.setMealId(jdbc.queryForObject("SELECT last_insert_rowid()", Integer.class));
            return meal;
        });
        when(dietItemRepository.save(any(DietItem.class))).thenAnswer(inv -> {
            DietItem item = inv.getArgument(0);
            int nth = itemSaveCount.incrementAndGet();
            if (failOnItem.get() > 0 && nth == failOnItem.get()) {
                // 模拟第 2 条明细写入失败：此时第 1 条已经 INSERT，必须随事务一起回滚
                throw new RuntimeException("simulated failure on item #" + nth);
            }
            jdbc.update("INSERT INTO diet_item (meal_id, food_id, eat_weight) VALUES (?, ?, ?)",
                    item.getMealId(), item.getFoodId(), item.getEatWeight());
            item.setItemId(jdbc.queryForObject("SELECT last_insert_rowid()", Integer.class));
            return item;
        });
        when(foodRepository.findById(2)).thenReturn(Optional.of(food(2, "鸡蛋(煮)")));
        when(foodRepository.findById(5)).thenReturn(Optional.of(food(5, "牛奶")));

        controller = new InternalWriteToolsController(
                Mockito.mock(ExerciseRecordRepository.class), userRepository, dietMealRepository,
                dietItemRepository, foodRepository, new DataSourceTransactionManager(dataSource), store,
                Mockito.mock(SubjectAccessService.class),
                Mockito.mock(ProfileCorrectionService.class));
        setToken(controller, "secret-tok");
    }

    @AfterEach
    void tearDown() throws IOException {
        try {
            jdbc.execute("PRAGMA wal_checkpoint(TRUNCATE)");
        } catch (RuntimeException ignored) {
            // 临时库即将删除
        }
        try (java.util.stream.Stream<Path> paths = Files.walk(tempDir)) {
            paths.sorted(Comparator.reverseOrder()).forEach(p -> {
                try {
                    Files.deleteIfExists(p);
                } catch (IOException ignored) {
                    // 临时目录清理失败不阻断用例
                }
            });
        }
    }

    @Test
    @DisplayName("第 2 条明细保存失败 → 第 1 条也不留在库里，整批三张表均无残留")
    void secondItemFailureRollsBackFirstItem() {
        failOnItem.set(2);
        ResponseEntity<Map<String, Object>> resp = controller.addDietBatch("secret-tok", body("batch-tx-fail"));

        assertEquals(HttpStatus.INTERNAL_SERVER_ERROR, resp.getStatusCode());
        assertEquals(0, count("diet_meal"), "餐次必须随事务回滚");
        assertEquals(0, count("diet_item"), "第 1 条明细不能留在库里");
        assertEquals(0, count("tool_write_idempotency"), "失败不缓存：认领行必须释放");
    }

    @Test
    @DisplayName("失败后用同一 token 重试 → 正常写 1 餐 + 2 明细；再试回放且不重复落库")
    void retryAfterFailureWritesWholeBatchOnce() {
        failOnItem.set(2);
        assertEquals(HttpStatus.INTERNAL_SERVER_ERROR,
                controller.addDietBatch("secret-tok", body("batch-tx-retry")).getStatusCode());

        // 同一 token 重试：上次已整体回滚，本次应写出完整一批
        failOnItem.set(0);
        ResponseEntity<Map<String, Object>> retried =
                controller.addDietBatch("secret-tok", body("batch-tx-retry"));
        assertEquals(HttpStatus.OK, retried.getStatusCode());
        Map<?, ?> data = (Map<?, ?>) retried.getBody().get("data");
        assertEquals(2, data.get("total"));
        assertEquals(2, data.get("written"));
        assertEquals(1, count("diet_meal"));
        assertEquals(2, count("diet_item"));

        // 第三次同 token：回放首次成功结果，不新增任何行
        ResponseEntity<Map<String, Object>> replay =
                controller.addDietBatch("secret-tok", body("batch-tx-retry"));
        assertEquals(HttpStatus.OK, replay.getStatusCode());
        Map<?, ?> replayData = (Map<?, ?>) replay.getBody().get("data");
        assertEquals(Boolean.TRUE, replayData.get("deduplicated"));
        assertEquals(data.get("meal_id"), replayData.get("meal_id"));
        assertNotEquals(null, replayData.get("items"));
        assertEquals(1, count("diet_meal"));
        assertEquals(2, count("diet_item"));
    }

    // ==================== 辅助 ====================

    private Map<String, Object> body(String token) {
        Map<String, Object> body = new HashMap<>();
        body.put("userId", 7);
        body.put("actorId", 7);
        body.put("mealType", "早餐");
        body.put("eatDate", java.time.LocalDate.now().toString());
        body.put("clientToken", token);
        List<Map<String, Object>> items = new ArrayList<>();
        items.add(line(2, 100));
        items.add(line(5, 250));
        body.put("items", items);
        return body;
    }

    private static Map<String, Object> line(int foodId, int eatWeight) {
        Map<String, Object> item = new LinkedHashMap<>();
        item.put("foodId", foodId);
        item.put("eatWeight", eatWeight);
        return item;
    }

    private static Food food(int id, String name) {
        Food food = new Food();
        food.setFoodId(id);
        food.setFoodName(name);
        food.setStatus("approved");
        return food;
    }

    private int count(String table) {
        Integer n = jdbc.queryForObject("SELECT COUNT(*) FROM " + table, Integer.class);
        return n == null ? 0 : n;
    }

    private void setToken(InternalWriteToolsController target, String value) {
        try {
            java.lang.reflect.Field f =
                    InternalWriteToolsController.class.getDeclaredField("internalToken");
            f.setAccessible(true);
            f.set(target, value);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    private static SQLiteDataSource newDataSource(Path dbFile) {
        SQLiteConfig config = new SQLiteConfig();
        config.setBusyTimeout(5000);
        config.setJournalMode(SQLiteConfig.JournalMode.WAL);
        SQLiteDataSource ds = new SQLiteDataSource(config);
        ds.setUrl("jdbc:sqlite:" + dbFile.toAbsolutePath());
        return ds;
    }
}
