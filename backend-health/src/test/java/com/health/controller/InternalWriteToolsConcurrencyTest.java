package com.health.controller;

import com.health.entity.DietItem;
import com.health.entity.DietMeal;
import com.health.entity.ExerciseRecord;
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
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.when;

/**
 * 写回端点幂等的并发验证（WP-11）。
 *
 * <p>幂等存储用<b>真实 SQLite</b>（真实唯一索引 + 真实事务），业务仓库用 mock 记录
 * "被写了几次"。这样能直接回答本包的核心问题：同 token 并发提交时，业务写入是否
 * 只有一次。控制器内部不再有任何进程内锁，去重完全由数据库裁决——所以这个用例
 * 等价于"两个实例同时收到重试"。</p>
 */
@DisplayName("写回端点同 token 并发去重")
class InternalWriteToolsConcurrencyTest {

    private static final Path MIGRATION =
            Paths.get("db", "migration", "2026-11-13-wp11-tool-write-idempotency.sql");
    private static final int THREADS = 8;

    private Path tempDir;
    private SQLiteDataSource dataSource;
    private JdbcTemplate jdbc;
    private ToolWriteIdempotencyStore store;
    private InternalWriteToolsController controller;

    private UserRepository userRepository;
    private ExerciseRecordRepository exerciseRecordRepository;
    private DietMealRepository dietMealRepository;
    private DietItemRepository dietItemRepository;
    private FoodRepository foodRepository;

    private final AtomicInteger exerciseWrites = new AtomicInteger();
    private final AtomicInteger mealWrites = new AtomicInteger();
    private final AtomicInteger itemWrites = new AtomicInteger();

    @BeforeEach
    void setUp() throws Exception {
        assertTrue(Files.exists(MIGRATION), "找不到迁移脚本: " + MIGRATION.toAbsolutePath());
        tempDir = Files.createTempDirectory("wp11-write-");
        dataSource = newDataSource(tempDir.resolve("health.db"));
        try (Connection conn = dataSource.getConnection()) {
            ScriptUtils.executeSqlScript(conn, new FileSystemResource(MIGRATION));
        }
        jdbc = new JdbcTemplate(dataSource);
        store = new ToolWriteIdempotencyStore(jdbc);

        userRepository = Mockito.mock(UserRepository.class);
        exerciseRecordRepository = Mockito.mock(ExerciseRecordRepository.class);
        dietMealRepository = Mockito.mock(DietMealRepository.class);
        dietItemRepository = Mockito.mock(DietItemRepository.class);
        foodRepository = Mockito.mock(FoodRepository.class);

        when(userRepository.existsById(7)).thenReturn(true);
        when(exerciseRecordRepository.save(any(ExerciseRecord.class))).thenAnswer(inv -> {
            ExerciseRecord r = inv.getArgument(0);
            r.setId(exerciseWrites.incrementAndGet());
            return r;
        });
        when(dietMealRepository.save(any(DietMeal.class))).thenAnswer(inv -> {
            DietMeal m = inv.getArgument(0);
            m.setMealId(mealWrites.incrementAndGet());
            return m;
        });
        when(dietItemRepository.save(any(DietItem.class))).thenAnswer(inv -> {
            DietItem i = inv.getArgument(0);
            i.setItemId(itemWrites.incrementAndGet());
            return i;
        });
        Food rice = new Food();
        rice.setFoodId(3);
        rice.setFoodName("米饭");
        rice.setStatus("approved");
        when(foodRepository.findById(3)).thenReturn(Optional.of(rice));

        controller = new InternalWriteToolsController(
                exerciseRecordRepository, userRepository, dietMealRepository, dietItemRepository,
                foodRepository, new DataSourceTransactionManager(dataSource), store,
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
    @DisplayName("8 线程同 token 提交运动写回 → 只写一条，其余回放/让路")
    void concurrentExerciseWithSameTokenWritesOnce() throws Exception {
        Map<String, Object> body = new HashMap<>();
        body.put("userId", 7);
        body.put("actorId", 7);
        body.put("exerciseType", "跑步");
        body.put("durationMin", 30);
        body.put("clientToken", "ex-concurrent-1");

        List<ResponseEntity<Map<String, Object>>> responses =
                fireConcurrently(() -> controller.addExercise("secret-tok", body));

        assertEquals(1, exerciseWrites.get(), "同 token 并发只允许一条业务写入");
        assertEquals(1, countRows());
        assertTrue(hasSuccessWithoutDedup(responses), "应有一笔是首次写入（非回放）");
        for (ResponseEntity<Map<String, Object>> resp : responses) {
            assertTrue(resp.getStatusCode() == HttpStatus.OK
                            || resp.getStatusCode() == HttpStatus.CONFLICT,
                    "除成功/让路外不应出现其它状态: " + resp.getStatusCode());
        }
    }

    @Test
    @DisplayName("8 线程同 token 提交饮食写回 → 餐次/明细各只写一条")
    void concurrentDietWithSameTokenWritesOnce() throws Exception {
        Map<String, Object> body = new HashMap<>();
        body.put("userId", 7);
        body.put("actorId", 7);
        body.put("mealType", "午餐");
        body.put("foodId", 3);
        body.put("eatWeight", 200);
        body.put("clientToken", "diet-concurrent-1");

        List<ResponseEntity<Map<String, Object>>> responses =
                fireConcurrently(() -> controller.addDiet("secret-tok", body));

        assertEquals(1, mealWrites.get(), "同 token 并发只允许写一个餐次");
        assertEquals(1, itemWrites.get(), "同 token 并发只允许写一条明细");
        assertEquals(1, countRows());
        assertTrue(hasSuccessWithoutDedup(responses));
    }

    @Test
    @DisplayName("串行重试：同 token 同内容 → 200 回放首次结果，不重复落库")
    void retryWithSameContentReplays() {
        Map<String, Object> first = new HashMap<>();
        first.put("userId", 7);
        first.put("actorId", 7);
        first.put("exerciseType", "跑步");
        first.put("durationMin", 30);
        first.put("clientToken", "ex-retry-same-1");

        ResponseEntity<Map<String, Object>> r1 = controller.addExercise("secret-tok", first);
        assertEquals(HttpStatus.OK, r1.getStatusCode());
        assertEquals(Boolean.TRUE, r1.getBody().get("ok"));

        ResponseEntity<Map<String, Object>> r2 =
                controller.addExercise("secret-tok", new HashMap<>(first));

        assertEquals(HttpStatus.OK, r2.getStatusCode());
        Map<?, ?> data = (Map<?, ?>) r2.getBody().get("data");
        assertEquals(Boolean.TRUE, data.get("deduplicated"));
        assertEquals(30, data.get("duration_min"));
        assertEquals(1, exerciseWrites.get());
    }

    @Test
    @DisplayName("串行重试：同 token 改了时长 → 409 内容冲突，不回放旧值、不重复落库")
    void retryWithDifferentContentConflicts() {
        Map<String, Object> first = new HashMap<>();
        first.put("userId", 7);
        first.put("actorId", 7);
        first.put("exerciseType", "跑步");
        first.put("durationMin", 30);
        first.put("clientToken", "ex-retry-diff-1");

        ResponseEntity<Map<String, Object>> r1 = controller.addExercise("secret-tok", first);
        assertEquals(HttpStatus.OK, r1.getStatusCode());

        Map<String, Object> retry = new HashMap<>(first);
        retry.put("durationMin", 60);
        ResponseEntity<Map<String, Object>> r2 = controller.addExercise("secret-tok", retry);

        assertEquals(HttpStatus.CONFLICT, r2.getStatusCode());
        assertEquals("IDEMPOTENCY_CONTENT_CONFLICT", r2.getBody().get("code"));
        assertEquals(Boolean.TRUE, r2.getBody().get("conflict"));
        assertEquals(1, exerciseWrites.get(), "冲突时不能再写一条，也不能回放旧值当成功");
    }

    @Test
    @DisplayName("失败不缓存：首次写入抛错，同 token 重试可以正常写入且只留一条")
    void failureIsNotCached() {
        Map<String, Object> body = new HashMap<>();
        body.put("userId", 7);
        body.put("actorId", 7);
        body.put("exerciseType", "跑步");
        body.put("durationMin", 30);
        body.put("clientToken", "ex-fail-1");

        when(exerciseRecordRepository.save(any(ExerciseRecord.class)))
                .thenThrow(new RuntimeException("db down"));
        assertThrows(RuntimeException.class, () -> controller.addExercise("secret-tok", body));
        assertEquals(0, countRows(), "写失败后认领行应被释放，不能留下成功标记");

        when(exerciseRecordRepository.save(any(ExerciseRecord.class))).thenAnswer(inv -> {
            ExerciseRecord r = inv.getArgument(0);
            r.setId(101);
            return r;
        });
        ResponseEntity<Map<String, Object>> resp = controller.addExercise("secret-tok", body);

        assertEquals(HttpStatus.OK, resp.getStatusCode());
        Map<?, ?> data = (Map<?, ?>) resp.getBody().get("data");
        assertEquals(101, data.get("id"));
        assertEquals(1, countRows());
    }

    // ==================== 辅助 ====================

    private List<ResponseEntity<Map<String, Object>>> fireConcurrently(Call call) throws Exception {
        ExecutorService pool = Executors.newFixedThreadPool(THREADS);
        CountDownLatch start = new CountDownLatch(1);
        List<Future<ResponseEntity<Map<String, Object>>>> futures = new ArrayList<>();
        try {
            for (int i = 0; i < THREADS; i++) {
                futures.add(pool.submit(() -> {
                    start.await();
                    return call.invoke();
                }));
            }
            start.countDown();
            List<ResponseEntity<Map<String, Object>>> results = new ArrayList<>();
            for (Future<ResponseEntity<Map<String, Object>>> f : futures) {
                ResponseEntity<Map<String, Object>> resp = f.get(15, TimeUnit.SECONDS);
                assertNotNull(resp);
                results.add(resp);
            }
            return results;
        } finally {
            pool.shutdownNow();
        }
    }

    private static boolean hasSuccessWithoutDedup(List<ResponseEntity<Map<String, Object>>> responses) {
        for (ResponseEntity<Map<String, Object>> resp : responses) {
            if (resp.getStatusCode() != HttpStatus.OK) {
                continue;
            }
            Map<?, ?> data = (Map<?, ?>) resp.getBody().get("data");
            if (data != null && data.get("deduplicated") == null) {
                return true;
            }
        }
        return false;
    }

    private int countRows() {
        Integer n = jdbc.queryForObject("SELECT COUNT(*) FROM tool_write_idempotency", Integer.class);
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

    /** 可抛异常的调用，避免在 lambda 里包 try/catch。 */
    private interface Call {
        ResponseEntity<Map<String, Object>> invoke() throws Exception;
    }
}
