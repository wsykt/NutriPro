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
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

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
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyIterable;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.Mockito.when;

/**
 * 一餐记录的"改/删"事务边界（docs/209）。
 *
 * <p>要钉住的问题：改份量/改食物时先删旧明细、再逐条写新明细，
 * 如果第 2 条新明细写失败，旧明细会不会已经没了、库里留下半条记录？
 * 这里用真实 SQLite + 真实事务管理器验证：整体回滚后旧明细与餐次字段
 * 都保持修改前的样子。</p>
 */
@DisplayName("单餐修改：失败不留半条脏数据")
class DietMealUpdateTransactionTest {

    private Path tempDir;
    private SQLiteDataSource dataSource;
    private JdbcTemplate jdbc;
    private DietService dietService;
    private final AtomicInteger itemSaveCount = new AtomicInteger();
    private final AtomicInteger failOnItem = new AtomicInteger();

    @BeforeEach
    void setUp() throws Exception {
        tempDir = Files.createTempDirectory("diet-meal-update-tx-");
        dataSource = newDataSource(tempDir.resolve("health.db"));
        jdbc = new JdbcTemplate(dataSource);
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

        when(dietMealRepository.findById(100)).thenAnswer(inv -> {
            List<Map<String, Object>> rows = jdbc.queryForList(
                    "SELECT meal_id, user_id, eat_date, meal_type, remark, revision FROM diet_meal WHERE meal_id = 100");
            if (rows.isEmpty()) return Optional.empty();
            Map<String, Object> row = rows.get(0);
            DietMeal meal = new DietMeal();
            meal.setMealId(((Number) row.get("meal_id")).intValue());
            meal.setUserId(((Number) row.get("user_id")).intValue());
            meal.setEatDate(String.valueOf(row.get("eat_date")));
            meal.setMealType(String.valueOf(row.get("meal_type")));
            meal.setRemark(row.get("remark") == null ? null : String.valueOf(row.get("remark")));
            meal.setRevision(((Number) row.get("revision")).longValue());
            return Optional.of(meal);
        });
        when(dietMealRepository.casUpdateMeal(anyInt(), anyLong(), any(), any(), any())).thenAnswer(inv -> {
            int mealId = inv.getArgument(0);
            long expected = inv.getArgument(1);
            String eatDate = inv.getArgument(2);
            String mealType = inv.getArgument(3);
            String remark = inv.getArgument(4);
            // 与生产 SQL 同义：字段更新 + revision 恰好 +1，并且带版本比对
            return jdbc.update("UPDATE diet_meal SET eat_date = ?, meal_type = ?, remark = ?, "
                            + "revision = revision + 1 WHERE meal_id = ? AND revision = ?",
                    eatDate, mealType, remark, mealId, expected);
        });
        Mockito.doAnswer(inv -> {
            DietMeal meal = inv.getArgument(0);
            // 与生产 @Version DELETE 同义：带版本比对删除
            return jdbc.update("DELETE FROM diet_meal WHERE meal_id = ? AND revision = ?",
                    meal.getMealId(), meal.getRevision());
        }).when(dietMealRepository).delete(any(DietMeal.class));
        when(dietItemRepository.findByMealId(100)).thenAnswer(inv -> {
            List<DietItem> items = new ArrayList<>();
            for (Map<String, Object> row : jdbc.queryForList(
                    "SELECT item_id, meal_id, food_id, eat_weight FROM diet_item WHERE meal_id = 100 ORDER BY item_id")) {
                DietItem item = new DietItem();
                item.setItemId(((Number) row.get("item_id")).intValue());
                item.setMealId(((Number) row.get("meal_id")).intValue());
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

        dietService = new DietService(dietMealRepository, dietItemRepository,
                foodRepository, Mockito.mock(UserRepository.class));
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
    @DisplayName("第 2 条新明细写失败 → 旧明细与餐次字段全部回滚")
    void secondItemFailureKeepsOldMealIntact() {
        failOnItem.set(2);
        assertThrows(RuntimeException.class, () -> inTransaction(() ->
                dietService.updateMeal(7, 100, request("午餐", 150, 250))));

        assertEquals(1, count("diet_item"), "旧明细必须还在，不能只剩一条新明细");
        Map<String, Object> old = jdbc.queryForMap(
                "SELECT food_id, eat_weight FROM diet_item WHERE meal_id = 100");
        assertEquals(2, ((Number) old.get("food_id")).intValue());
        assertEquals(100.0, ((Number) old.get("eat_weight")).doubleValue(), 0.001);

        Map<String, Object> meal = jdbc.queryForMap(
                "SELECT meal_type, remark FROM diet_meal WHERE meal_id = 100");
        assertEquals("早餐", meal.get("meal_type"), "餐次字段不能被半截修改");
        assertEquals("原记录", meal.get("remark"));
    }

    @Test
    @DisplayName("修改成功后营养随新份量重算；基于最新版本重复提交不会累加明细")
    void updateIsAtomicAndIdempotentInEffect() {
        Map<String, Object> first = inTransaction(() ->
                dietService.updateMeal(7, 100, request("午餐", 150, 250)));

        assertEquals(2, count("diet_item"));
        long firstRevision = ((Number) first.get("revision")).longValue();
        assertEquals(1L, firstRevision, "成功修改返回下一个版本号");
        assertEquals(dbRevision(), firstRevision, "响应 revision 必须等于提交后库内实际值");
        @SuppressWarnings("unchecked")
        Map<String, Object> nutrition = (Map<String, Object>) first.get("nutrition");
        @SuppressWarnings("unchecked")
        Map<String, Object> totals = (Map<String, Object>) nutrition.get("totals");
        assertTrue(((BigDecimal) totals.get("calorie")).doubleValue() > 0);

        // 拿响应里的 revision 立刻再改一次：必须成功，而不是 409
        itemSaveCount.set(0);
        Map<String, Object> second = inTransaction(() ->
                dietService.updateMeal(7, 100, request("午餐", 150, 250, firstRevision)));
        assertEquals(2, count("diet_item"));
        assertNull(second.get("error"));
        assertEquals("午餐", second.get("meal_type"));
        assertEquals(firstRevision + 1, ((Number) second.get("revision")).longValue());
        assertEquals(dbRevision(), ((Number) second.get("revision")).longValue());
    }

    @Test
    @DisplayName("只改明细（餐次/备注/日期都不变）：版本仍 +1，响应等于库内实际值，可连续修改")
    void responseRevisionMatchesDbWhenOnlyItemsChange() {
        Map<String, Object> first = inTransaction(() ->
                dietService.updateMeal(7, 100, itemsOnlyRequest(120)));
        long firstRevision = ((Number) first.get("revision")).longValue();
        assertEquals(1L, firstRevision, "只改明细也必须推进版本，否则并发改动检测不到");
        assertEquals(dbRevision(), firstRevision, "响应 revision 必须等于库内实际值");
        assertEquals("早餐", first.get("meal_type"), "未传餐次时保留原餐次");
        assertEquals("原记录", first.get("remark"));

        Map<String, Object> second = inTransaction(() ->
                dietService.updateMeal(7, 100, itemsOnlyRequest(130, firstRevision)));
        assertEquals(dbRevision(), ((Number) second.get("revision")).longValue());
        assertEquals(firstRevision + 1, dbRevision());
        assertEquals(2, count("diet_item"), "整餐替换而不是累加明细");
    }

    @Test
    @DisplayName("删除：响应 revision 等于删除前库内值，提交后行确实不存在")
    void deleteResponseRevisionMatchesRowBeforeDelete() {
        long before = dbRevision();
        Long deletedRevision = inTransaction(() -> dietService.deleteMeal(7, 100, before));

        assertEquals(before, deletedRevision.longValue(), "删除响应返回被删行的实际版本");
        assertEquals(0, count("diet_meal"), "删除已提交，行不存在");
        assertEquals(0, count("diet_item"));
    }

    @Test
    @DisplayName("两个客户端基于同一版本各改一次：第二次被拒绝，不覆盖第一次")
    void staleClientCannotOverwriteFirstWriter() {
        // 客户端 A 读取到版本 0，提交修改成功
        inTransaction(() -> dietService.updateMeal(7, 100, request("午餐", 150, 250)));
        assertEquals(2, count("diet_item"), "A 改成 2 条明细");
        assertEquals(1L, ((Number) jdbc.queryForObject(
                "SELECT revision FROM diet_meal WHERE meal_id = 100", Number.class)).longValue());

        // 客户端 B 也基于版本 0 提交，内容完全不同：必须被拒，而不是静默覆盖
        BusinessException conflict = assertThrows(BusinessException.class, () ->
                inTransaction(() -> dietService.updateMeal(7, 100,
                        request("晚餐", 300, 400, 0L))));
        assertEquals(ErrorCode.DIET_MEAL_CHANGED, conflict.getErrorCode());

        // 库里仍是 A 写的午餐 150/250，一条都没有被 B 改掉
        Map<String, Object> meal = jdbc.queryForMap(
                "SELECT meal_type, revision FROM diet_meal WHERE meal_id = 100");
        assertEquals("午餐", meal.get("meal_type"));
        assertEquals(1L, ((Number) meal.get("revision")).longValue());
        List<Map<String, Object>> items = jdbc.queryForList(
                "SELECT food_id, eat_weight FROM diet_item WHERE meal_id = 100 ORDER BY food_id");
        assertEquals(2, items.size());
        assertEquals(150.0, ((Number) items.get(0).get("eat_weight")).doubleValue(), 0.001);
        assertEquals(250.0, ((Number) items.get(1).get("eat_weight")).doubleValue(), 0.001);

        // 删除同理：B 仍拿版本 0 删，必须被拒，记录还在
        BusinessException deleteConflict = assertThrows(BusinessException.class, () ->
                inTx(() -> dietService.deleteMeal(7, 100, 0L)));
        assertEquals(ErrorCode.DIET_MEAL_CHANGED, deleteConflict.getErrorCode());
        assertEquals(1, count("diet_meal"));
    }

    private <T> T inTransaction(java.util.function.Supplier<T> work) {
        TransactionTemplate template = new TransactionTemplate(new DataSourceTransactionManager(dataSource));
        return template.execute(status -> work.get());
    }

    private long dbRevision() {
        Number n = jdbc.queryForObject(
                "SELECT revision FROM diet_meal WHERE meal_id = 100", Number.class);
        return n == null ? 0L : n.longValue();
    }

    private void inTx(Runnable work) {
        TransactionTemplate template = new TransactionTemplate(new DataSourceTransactionManager(dataSource));
        template.execute(status -> {
            work.run();
            return null;
        });
    }

    private AddMealRequest request(String mealType, int eggWeight, int milkWeight) {
        return request(mealType, eggWeight, milkWeight, 0L);
    }

    /** 只换份量：不传餐次/日期/备注，餐次行本身没有字段变化。 */
    private AddMealRequest itemsOnlyRequest(int eggWeight) {
        return itemsOnlyRequest(eggWeight, 0L);
    }

    private AddMealRequest itemsOnlyRequest(int eggWeight, long expectedRevision) {
        AddMealRequest request = new AddMealRequest();
        request.setExpectedRevision(expectedRevision);
        request.setItems(Arrays.asList(item(2, eggWeight), item(5, 100)));
        return request;
    }

    private AddMealRequest request(String mealType, int eggWeight, int milkWeight, long expectedRevision) {
        AddMealRequest request = new AddMealRequest();
        request.setMealType(mealType);
        request.setRemark("已修改");
        request.setExpectedRevision(expectedRevision);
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

    private int count(String table) {
        Integer n = jdbc.queryForObject("SELECT COUNT(*) FROM " + table, Integer.class);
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
