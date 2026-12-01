package com.health.service;

import com.health.dto.AddMealRequest;
import com.health.entity.DietItem;
import com.health.entity.DietMeal;
import com.health.entity.Food;
import com.health.repository.DietItemRepository;
import com.health.repository.DietMealRepository;
import com.health.repository.FoodRepository;
import com.health.repository.UserRepository;
import com.health.util.BusinessException;
import com.health.util.ErrorCode;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.Mockito;
import org.sqlite.SQLiteConfig;
import org.sqlite.SQLiteDataSource;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.init.ScriptUtils;

import java.io.IOException;
import java.math.BigDecimal;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.stream.Stream;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyIterable;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.Mockito.when;

/**
 * 一餐修改/删除的并发控制与幂等（docs/221，2026-11-14）。
 *
 * <p>用真实 SQLite + 真实 {@link ToolWriteIdempotencyStore} 验证两件用 mock 证明不了的事：</p>
 * <ol>
 *   <li>两个客户端基于同一版本各改一次：第二次必须被拒，库里保持第一次的结果
 *       （修复前是后提交者静默覆盖）；</li>
 *   <li>同一 token 重复提交修改/删除只生效一次，且回放首次成功结果而不是报 404/409。</li>
 * </ol>
 */
@DisplayName("一餐修改/删除：并发冲突与幂等（真实 SQLite）")
class DietMealWriteServiceTest {

    private static final int MEAL_ID = 100;
    private static final int USER_ID = 7;

    private Path tempDir;
    private SQLiteDataSource dataSource;
    private JdbcTemplate jdbc;
    private DietMealWriteService writeService;
    private final AtomicInteger mealUpdateCount = new AtomicInteger();
    private final AtomicInteger mealDeleteCount = new AtomicInteger();
    private final AtomicInteger itemSaveCount = new AtomicInteger();
    private final AtomicInteger failOnItem = new AtomicInteger();

    @BeforeEach
    void setUp() throws Exception {
        tempDir = Files.createTempDirectory("diet-meal-write-");
        dataSource = newDataSource(tempDir.resolve("health.db"));
        jdbc = new JdbcTemplate(dataSource);
        try (java.sql.Connection conn = dataSource.getConnection()) {
            ScriptUtils.executeSqlScript(conn, new ClassPathResource("db/tool_write_idempotency.sql"));
        }
        jdbc.execute("CREATE TABLE diet_meal ("
                + "meal_id INTEGER PRIMARY KEY AUTOINCREMENT,"
                + "user_id INTEGER NOT NULL,"
                + "eat_date TEXT NOT NULL,"
                + "meal_type TEXT NOT NULL,"
                + "remark TEXT,"
                + "revision INTEGER NOT NULL DEFAULT 0)");
        jdbc.execute("CREATE TABLE diet_item ("
                + "item_id INTEGER PRIMARY KEY AUTOINCREMENT,"
                + "meal_id INTEGER NOT NULL,"
                + "food_id INTEGER NOT NULL,"
                + "eat_weight REAL NOT NULL)");
        jdbc.update("INSERT INTO diet_meal (meal_id, user_id, eat_date, meal_type, remark, revision) "
                + "VALUES (100, 7, '2026-11-13', '早餐', '原记录', 0)");
        jdbc.update("INSERT INTO diet_item (item_id, meal_id, food_id, eat_weight) VALUES (1, 100, 2, 100)");

        DietMealRepository dietMealRepository = Mockito.mock(DietMealRepository.class);
        DietItemRepository dietItemRepository = Mockito.mock(DietItemRepository.class);
        FoodRepository foodRepository = Mockito.mock(FoodRepository.class);

        when(dietMealRepository.findById(MEAL_ID)).thenAnswer(inv -> {
            List<Map<String, Object>> rows = jdbc.queryForList(
                    "SELECT meal_id, user_id, eat_date, meal_type, remark, revision FROM diet_meal WHERE meal_id = ?",
                    MEAL_ID);
            if (rows.isEmpty()) return Optional.empty();
            Map<String, Object> row = rows.get(0);
            DietMeal meal = new DietMeal();
            meal.setMealId(MEAL_ID);
            meal.setUserId(((Number) row.get("user_id")).intValue());
            meal.setEatDate(String.valueOf(row.get("eat_date")));
            meal.setMealType(String.valueOf(row.get("meal_type")));
            meal.setRemark(row.get("remark") == null ? null : String.valueOf(row.get("remark")));
            meal.setRevision(((Number) row.get("revision")).longValue());
            return Optional.of(meal);
        });
        when(dietMealRepository.casUpdateMeal(anyInt(), anyLong(), any(), any(), any()))
                .thenAnswer(inv -> {
                    mealUpdateCount.incrementAndGet();
                    int mealId = inv.getArgument(0);
                    long expected = inv.getArgument(1);
                    String eatDate = inv.getArgument(2);
                    String mealType = inv.getArgument(3);
                    String remark = inv.getArgument(4);
                    return jdbc.update("UPDATE diet_meal SET eat_date = ?, meal_type = ?, remark = ?, "
                                    + "revision = revision + 1 WHERE meal_id = ? AND revision = ?",
                            eatDate, mealType, remark, mealId, expected);
                });
        Mockito.doAnswer(inv -> {
            DietMeal meal = inv.getArgument(0);
            mealDeleteCount.incrementAndGet();
            return jdbc.update("DELETE FROM diet_meal WHERE meal_id = ? AND revision = ?",
                    meal.getMealId(), meal.getRevision());
        }).when(dietMealRepository).delete(any(DietMeal.class));
        when(dietItemRepository.findByMealId(MEAL_ID)).thenAnswer(inv -> {
            List<DietItem> items = new ArrayList<>();
            for (Map<String, Object> row : jdbc.queryForList(
                    "SELECT item_id, meal_id, food_id, eat_weight FROM diet_item WHERE meal_id = ? ORDER BY item_id",
                    MEAL_ID)) {
                DietItem item = new DietItem();
                item.setItemId(((Number) row.get("item_id")).intValue());
                item.setMealId(MEAL_ID);
                item.setFoodId(((Number) row.get("food_id")).intValue());
                item.setEatWeight(BigDecimal.valueOf(((Number) row.get("eat_weight")).doubleValue()));
                items.add(item);
            }
            return items;
        });
        Mockito.doAnswer(inv -> {
            Iterable<DietItem> items = inv.getArgument(0);
            for (DietItem item : items) {
                jdbc.update("DELETE FROM diet_item WHERE item_id = ?", item.getItemId());
            }
            return null;
        }).when(dietItemRepository).deleteAll(any());
        when(dietItemRepository.save(any(DietItem.class))).thenAnswer(inv -> {
            DietItem item = inv.getArgument(0);
            int nth = itemSaveCount.incrementAndGet();
            if (failOnItem.get() > 0 && nth == failOnItem.get()) {
                throw new RuntimeException("simulated failure on item #" + nth);
            }
            jdbc.update("INSERT INTO diet_item (meal_id, food_id, eat_weight) VALUES (?, ?, ?)",
                    item.getMealId(), item.getFoodId(), item.getEatWeight());
            item.setItemId(jdbc.queryForObject("SELECT last_insert_rowid()", Integer.class));
            return item;
        });
        when(foodRepository.findAllById(anyIterable())).thenReturn(Arrays.asList(
                food(2, "鸡蛋(煮)"), food(5, "牛奶")));

        DietService dietService = new DietService(dietMealRepository, dietItemRepository,
                foodRepository, Mockito.mock(UserRepository.class));
        ToolWriteIdempotencyStore store = new ToolWriteIdempotencyStore(jdbc);
        writeService = new DietMealWriteService(dietService, store,
                new DataSourceTransactionManager(dataSource));
    }

    @AfterEach
    void tearDown() throws IOException {
        try (Stream<Path> paths = Files.walk(tempDir)) {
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
    @DisplayName("同一 token 重复提交修改：只生效一次，第二次回放首次结果")
    void duplicateUpdateAppliesOnce() {
        Map<String, Object> first = writeService.updateMeal(USER_ID, MEAL_ID,
                request("午餐", 150, 250, 0L, "tok-update-1"));
        assertEquals(1L, ((Number) first.get("revision")).longValue());
        assertEquals(dbRevision(), ((Number) first.get("revision")).longValue(),
                "响应 revision 必须等于提交后库内实际值");

        Map<String, Object> second = writeService.updateMeal(USER_ID, MEAL_ID,
                request("午餐", 150, 250, 0L, "tok-update-1"));

        assertEquals(1, mealUpdateCount.get(), "第二次必须是回放，不能再执行一次修改");
        assertEquals(1L, ((Number) second.get("revision")).longValue(),
                "回放结果要和首次成功结果一致，前端才能继续编辑");
        assertEquals(2, count("diet_item"));
        Map<String, Object> row = jdbc.queryForMap(
                "SELECT connector, status FROM tool_write_idempotency WHERE client_token = ?",
                "tok-update-1");
        assertEquals("diet-meal-update", row.get("connector"));
        assertEquals("SUCCESS", row.get("status"));
    }

    @Test
    @DisplayName("拿一次 PUT 响应里的 revision 立刻再改一次：成功而不是 409（回归：响应曾比库内小 1）")
    void responseRevisionCanBeUsedImmediately() {
        Map<String, Object> first = writeService.updateMeal(USER_ID, MEAL_ID,
                request("午餐", 150, 250, 0L, "tok-chain-1"));
        long responseRevision = ((Number) first.get("revision")).longValue();
        assertEquals(dbRevision(), responseRevision);

        Map<String, Object> second = writeService.updateMeal(USER_ID, MEAL_ID,
                request("午餐", 160, 260, responseRevision, "tok-chain-2"));

        assertEquals(responseRevision + 1, ((Number) second.get("revision")).longValue());
        assertEquals(responseRevision + 1, dbRevision());
        assertEquals(2, count("diet_item"));
    }

    @Test
    @DisplayName("同一 token 重复删除：只删一次，第二次回放成功而不是 404")
    void duplicateDeleteAppliesOnce() {
        Map<String, Object> first = writeService.deleteMeal(USER_ID, MEAL_ID, 0L, "tok-delete-1");
        assertEquals(Boolean.TRUE, first.get("deleted"));
        assertEquals(0L, ((Number) first.get("revision")).longValue(), "返回被删行删除前的版本");

        // 记录已经没了；若没有幂等回放，这里会因找不到记录返回 null（前端看到 404）
        Map<String, Object> second = writeService.deleteMeal(USER_ID, MEAL_ID, 0L, "tok-delete-1");
        assertEquals(first.get("revision"), second.get("revision"), "回放首次结果");

        assertEquals(1, mealDeleteCount.get(), "删除只执行一次");
        assertEquals(0, count("diet_meal"));
        Map<String, Object> row = jdbc.queryForMap(
                "SELECT connector, status FROM tool_write_idempotency WHERE client_token = ?",
                "tok-delete-1");
        assertEquals("diet-meal-delete", row.get("connector"));
        assertEquals("SUCCESS", row.get("status"));
    }

    @Test
    @DisplayName("两个客户端基于同一版本各改一次：第二次被拒，第一次的修改完整保留")
    void staleUpdateRejectedWithoutOverwrite() {
        writeService.updateMeal(USER_ID, MEAL_ID, request("午餐", 150, 250, 0L, "tok-client-a"));

        BusinessException conflict = assertThrows(BusinessException.class, () ->
                writeService.updateMeal(USER_ID, MEAL_ID, request("晚餐", 300, 400, 0L, "tok-client-b")));

        assertEquals(ErrorCode.DIET_MEAL_CHANGED, conflict.getErrorCode());
        assertEquals(409, conflict.getStatus().value());
        assertEquals(1, mealUpdateCount.get(), "冲突请求不能执行第二次修改");
        assertEquals("午餐", jdbc.queryForObject(
                "SELECT meal_type FROM diet_meal WHERE meal_id = 100", String.class));
        List<Map<String, Object>> items = jdbc.queryForList(
                "SELECT eat_weight FROM diet_item WHERE meal_id = 100 ORDER BY food_id");
        assertEquals(2, items.size());
        assertEquals(150.0, ((Number) items.get(0).get("eat_weight")).doubleValue(), 0.001);
        assertEquals(250.0, ((Number) items.get(1).get("eat_weight")).doubleValue(), 0.001);
        assertEquals(0, countToken("tok-client-b"), "冲突失败不缓存幂等结果，可带着新版本重试");
    }

    @Test
    @DisplayName("删除同样受版本号保护：拿旧版本删除被拒，记录还在")
    void staleDeleteRejected() {
        writeService.updateMeal(USER_ID, MEAL_ID, request("午餐", 150, 250, 0L, "tok-update-2"));

        BusinessException conflict = assertThrows(BusinessException.class, () ->
                writeService.deleteMeal(USER_ID, MEAL_ID, 0L, "tok-delete-stale"));

        assertEquals(ErrorCode.DIET_MEAL_CHANGED, conflict.getErrorCode());
        assertEquals(1, count("diet_meal"));
        assertEquals(0, mealDeleteCount.get());
    }

    @Test
    @DisplayName("写入中途失败：旧数据回滚、认领释放，同一 token 可立即重试成功")
    void failedUpdateLeavesNoDirtyDataAndCanRetry() {
        failOnItem.set(2);
        assertThrows(RuntimeException.class, () ->
                writeService.updateMeal(USER_ID, MEAL_ID, request("午餐", 150, 250, 0L, "tok-retry")));

        assertEquals(1, count("diet_item"), "失败后旧明细必须还在，不能只剩半条");
        assertEquals("早餐", jdbc.queryForObject(
                "SELECT meal_type FROM diet_meal WHERE meal_id = 100", String.class));
        assertEquals(0, countToken("tok-retry"), "失败必须释放认领，否则重试会被误判为处理中");

        failOnItem.set(0);
        itemSaveCount.set(0);
        Map<String, Object> retried = writeService.updateMeal(USER_ID, MEAL_ID,
                request("午餐", 150, 250, 0L, "tok-retry"));
        assertEquals(1L, ((Number) retried.get("revision")).longValue());
        assertEquals(2, count("diet_item"));
    }

    private AddMealRequest request(String mealType, int eggWeight, int milkWeight,
                                   long expectedRevision, String token) {
        AddMealRequest request = new AddMealRequest();
        request.setMealType(mealType);
        request.setRemark("已修改");
        request.setExpectedRevision(expectedRevision);
        request.setClientToken(token);
        request.setItems(Arrays.asList(item(2, eggWeight), item(5, milkWeight)));
        return request;
    }

    private AddMealRequest.MealItem item(int foodId, int weight) {
        AddMealRequest.MealItem item = new AddMealRequest.MealItem();
        item.setFoodId(foodId);
        item.setEatWeight(BigDecimal.valueOf(weight));
        return item;
    }

    private static Food food(int id, String name) {
        Food food = new Food();
        food.setFoodId(id);
        food.setFoodName(name);
        food.setStatus("approved");
        food.setCalorie(BigDecimal.valueOf(140));
        food.setProtein(BigDecimal.valueOf(12));
        food.setFat(BigDecimal.valueOf(9));
        food.setCarb(BigDecimal.valueOf(1));
        return food;
    }

    private long dbRevision() {
        Number n = jdbc.queryForObject(
                "SELECT revision FROM diet_meal WHERE meal_id = " + MEAL_ID, Number.class);
        return n == null ? 0L : n.longValue();
    }

    private int count(String table) {
        Integer n = jdbc.queryForObject("SELECT COUNT(*) FROM " + table, Integer.class);
        return n == null ? 0 : n;
    }

    private int countToken(String token) {
        Integer n = jdbc.queryForObject(
                "SELECT COUNT(*) FROM tool_write_idempotency WHERE client_token = ?", Integer.class, token);
        return n == null ? 0 : n;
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
