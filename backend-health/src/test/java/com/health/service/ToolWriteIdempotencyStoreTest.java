package com.health.service;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.sqlite.SQLiteConfig;
import org.sqlite.SQLiteDataSource;
import org.springframework.core.io.FileSystemResource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.init.ScriptUtils;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * 写回幂等存储的真实 SQLite 测试（WP-11）。
 *
 * <p>不用 mock：这一层的价值全在"唯一索引 + 事务"上，用内存假实现验证等于没验证。
 * 每个用例在独立临时库上执行真实迁移脚本，并发用例用多线程直连同一个库文件。</p>
 */
@DisplayName("写回幂等存储（真实 SQLite）")
class ToolWriteIdempotencyStoreTest {

    private static final Path MIGRATION =
            Paths.get("db", "migration", "2026-11-13-wp11-tool-write-idempotency.sql");
    private static final String TOKEN = "tok-abc";
    private static final String HASH_A = "hash-content-a";
    private static final String HASH_B = "hash-content-b";

    private Path tempDir;
    private SQLiteDataSource dataSource;
    private JdbcTemplate jdbc;
    private ToolWriteIdempotencyStore store;

    @BeforeEach
    void setUp() throws Exception {
        assertTrue(Files.exists(MIGRATION), "找不到迁移脚本: " + MIGRATION.toAbsolutePath());
        tempDir = Files.createTempDirectory("wp11-idem-");
        dataSource = newDataSource(tempDir.resolve("health.db"));
        applyMigration(dataSource);
        jdbc = new JdbcTemplate(dataSource);
        store = new ToolWriteIdempotencyStore(jdbc);
    }

    @AfterEach
    void tearDown() throws IOException {
        try {
            jdbc.execute("PRAGMA wal_checkpoint(TRUNCATE)");
        } catch (RuntimeException ignored) {
            // 临时库即将删除，checkpoint 失败不影响结论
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

    // ==================== 迁移脚本 ====================

    @Test
    @DisplayName("迁移脚本可重复执行：连跑两次不报错，表/索引各只有一份")
    void migrationScriptIsIdempotent() throws Exception {
        applyMigration(dataSource);

        Integer tables = jdbc.queryForObject(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='tool_write_idempotency'",
                Integer.class);
        Integer indexes = jdbc.queryForObject(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='index' AND tbl_name='tool_write_idempotency'",
                Integer.class);
        assertEquals(1, tables);
        // 唯一索引 + 过期索引（sqlite 的自动索引 sqlite_autoindex_* 不计入，因为用的是显式索引）
        assertEquals(2, indexes);

        Integer hashColumns = jdbc.queryForObject(
                "SELECT COUNT(*) FROM pragma_table_info('tool_write_idempotency') WHERE name='request_hash'",
                Integer.class);
        assertEquals(1, hashColumns, "迁移脚本必须建出 request_hash 列（docs/198）");

        Integer claimColumns = jdbc.queryForObject(
                "SELECT COUNT(*) FROM pragma_table_info('tool_write_idempotency') WHERE name='claim_id'",
                Integer.class);
        assertEquals(1, claimColumns, "迁移脚本必须建出 claim_id 列（docs/223 认领凭证）");
    }

    // ==================== 内容指纹 / 内容冲突（docs/198） ====================

    @Test
    @DisplayName("同 token 同内容：仍回放首次结果，不重复写")
    void sameTokenSameContentReplays() {
        ToolWriteIdempotencyStore.Claim first =
                store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A);
        assertTrue(first.isAcquired());
        store.markSuccess(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, first.claimId(), data(1));

        ToolWriteIdempotencyStore.Claim replay =
                store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A);
        assertTrue(replay.isDone());
        assertFalse(replay.isConflict());
        assertEquals(1, replay.data().get("id"));
        assertEquals(1, countRows());
    }

    @Test
    @DisplayName("同 token 不同内容（份量变了）：明确冲突，不回放、不新增行")
    void sameTokenDifferentContentConflicts() {
        ToolWriteIdempotencyStore.Claim first =
                store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A);
        assertTrue(first.isAcquired());
        store.markSuccess(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, first.claimId(), data(1));

        ToolWriteIdempotencyStore.Claim conflict =
                store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_B);
        assertTrue(conflict.isConflict());
        assertFalse(conflict.isDone());
        assertFalse(conflict.isAcquired());
        assertEquals(1, countRows());
        // 首次结果仍然留在表里，供"内容一致的重试"回放
        assertEquals(1, store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A)
                .data().get("id"));
    }

    @Test
    @DisplayName("历史行没有指纹（request_hash=NULL）：不静默回放，按冲突处理")
    void legacyRowWithoutHashConflicts() {
        long now = System.currentTimeMillis();
        jdbc.update("INSERT INTO tool_write_idempotency "
                        + "(user_id, connector, client_token, status, result_json, request_hash, created_at, expires_at) "
                        + "VALUES (?, ?, ?, 'SUCCESS', ?, NULL, ?, ?)",
                7, ToolWriteIdempotencyStore.CONNECTOR_EXERCISE_ADD, TOKEN,
                "{\"id\":99}", now, now + 60_000L);

        ToolWriteIdempotencyStore.Claim claim =
                store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_EXERCISE_ADD, TOKEN, HASH_A);
        assertTrue(claim.isConflict(), "无指纹的旧行无法证明内容一致，必须冲突而不是回放");
        assertEquals(1, countRows());
    }

    @Test
    @DisplayName("指纹稳定且对会落库的字段敏感")
    void fingerprintIsStableAndContentSensitive() {
        Map<String, Object> a = new LinkedHashMap<>();
        a.put("userId", 7);
        a.put("eatWeight", 200);
        a.put("foodId", 12);

        Map<String, Object> b = new LinkedHashMap<>();  // 插入顺序不同
        b.put("foodId", 12);
        b.put("userId", 7);
        b.put("eatWeight", 200);

        Map<String, Object> changedWeight = new LinkedHashMap<>(a);
        changedWeight.put("eatWeight", 250);

        Map<String, Object> extraItem = new LinkedHashMap<>(a);
        extraItem.put("note", "加了一条明细");

        String fa = ToolWriteIdempotencyStore.fingerprint(a);
        assertEquals(fa, ToolWriteIdempotencyStore.fingerprint(b), "key 顺序不影响指纹");
        assertEquals(64, fa.length());
        assertFalse(fa.equals(ToolWriteIdempotencyStore.fingerprint(changedWeight)));
        assertFalse(fa.equals(ToolWriteIdempotencyStore.fingerprint(extraItem)));
    }

    // ==================== 认领 / 回放 / 失败不缓存 ====================

    @Test
    @DisplayName("认领 → 标记成功 → 同 token 再认领直接回放首次结果")
    void successIsReplayable() {
        ToolWriteIdempotencyStore.Claim first =
                store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A);
        assertTrue(first.isAcquired());

        Map<String, Object> data = new LinkedHashMap<>();
        data.put("meal_id", 55);
        data.put("item_id", 66);
        data.put("eat_weight", 200);
        store.markSuccess(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, first.claimId(), data);

        ToolWriteIdempotencyStore.Claim replay =
                store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A);
        assertTrue(replay.isDone());
        assertEquals(55, replay.data().get("meal_id"));
        assertEquals(66, replay.data().get("item_id"));
        assertEquals(1, countRows());
    }

    @Test
    @DisplayName("失败不缓存：release 后同一 token 可重新认领")
    void releasedClaimCanBeReacquired() {
        ToolWriteIdempotencyStore.Claim first =
                store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_EXERCISE_ADD, TOKEN, HASH_A);
        assertTrue(first.isAcquired());
        store.release(7, ToolWriteIdempotencyStore.CONNECTOR_EXERCISE_ADD, TOKEN, first.claimId());

        ToolWriteIdempotencyStore.Claim again =
                store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_EXERCISE_ADD, TOKEN, HASH_A);
        assertTrue(again.isAcquired());
        assertEquals(1, countRows());
    }

    @Test
    @DisplayName("不同写端点 / 不同用户用同一 token 互不影响")
    void tokenScopedByUserAndConnector() {
        assertTrue(store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A).isAcquired());
        assertTrue(store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_EXERCISE_ADD, TOKEN, HASH_A).isAcquired());
        assertTrue(store.claim(8, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A).isAcquired());
        assertEquals(3, countRows());
    }

    @Test
    @DisplayName("租约到期：崩溃残留的 IN_PROGRESS 行可被重新认领")
    void expiredLeaseCanBeReclaimed() {
        ToolWriteIdempotencyStore shortLease =
                new ToolWriteIdempotencyStore(jdbc, 60_000L, 0L, 100L);
        assertTrue(shortLease.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A).isAcquired());

        // 租约为 0，第二笔即可删除过期行并重新认领（模拟"上一次进程写完前崩了"）
        ToolWriteIdempotencyStore.Claim second =
                shortLease.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A);
        assertTrue(second.isAcquired());
        assertEquals(1, countRows());
    }

    @Test
    @DisplayName("租约过期被接管后：旧执行者不能把新认领标记成功")
    void expiredOwnerCannotMarkSuccessNewClaim() {
        // 第一笔认领租约 0ms（模拟执行中崩溃/超时），第二笔立即接管
        ToolWriteIdempotencyStore zeroLease = new ToolWriteIdempotencyStore(jdbc, 60_000L, 0L, 100L);
        ToolWriteIdempotencyStore.Claim old =
                zeroLease.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A);
        assertTrue(old.isAcquired());

        ToolWriteIdempotencyStore.Claim takeover =
                zeroLease.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A);
        assertTrue(takeover.isAcquired(), "过期行应可被重新认领");
        assertNotEquals(old.claimId(), takeover.claimId(), "每次认领必须有独立凭证");

        // 旧执行者迟到：拿着旧凭证提交，必须失败而不是覆盖新认领
        assertThrows(IllegalStateException.class, () ->
                zeroLease.markSuccess(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN,
                        old.claimId(), data(1)));
        assertEquals("IN_PROGRESS", statusOf(ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD));

        // 新认领者提交自己的结果，回放的是它写的数据
        zeroLease.markSuccess(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN,
                takeover.claimId(), data(2));
        assertEquals(2, store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A)
                .data().get("id"));
    }

    @Test
    @DisplayName("租约过期被接管后：旧执行者的补偿释放不能删掉新认领")
    void expiredOwnerCannotReleaseNewClaim() {
        ToolWriteIdempotencyStore zeroLease = new ToolWriteIdempotencyStore(jdbc, 60_000L, 0L, 100L);
        ToolWriteIdempotencyStore.Claim old =
                zeroLease.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A);
        assertTrue(old.isAcquired());
        // 接管者用正常租约认领：此时行处于受保护状态
        ToolWriteIdempotencyStore.Claim takeover =
                store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A);
        assertTrue(takeover.isAcquired());

        // 旧执行者失败后补偿：不能删除新认领者的行
        store.release(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, old.claimId());
        assertEquals(1, countRows(), "新认领行必须还在");
        assertEquals("IN_PROGRESS", statusOf(ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD));

        // 新认领仍在保护中：第三笔请求拿到 BUSY，不会并发写入
        assertTrue(store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A).isBusy());
    }

    @Test
    @DisplayName("缺少认领凭证：拒绝标记成功，也不删除任何行（fail-closed）")
    void missingClaimIdFailsClosed() {
        assertTrue(store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A).isAcquired());

        assertThrows(IllegalStateException.class, () ->
                store.markSuccess(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, null, data(1)));
        store.release(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, null);

        assertEquals(1, countRows());
        assertEquals("IN_PROGRESS", statusOf(ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD));
    }

    @Test
    @DisplayName("过期清理只删过期行")
    void purgeExpiredRemovesOnlyExpiredRows() {
        ToolWriteIdempotencyStore shortRetention =
                new ToolWriteIdempotencyStore(jdbc, 1L, 60_000L, 100L);
        ToolWriteIdempotencyStore.Claim old =
                shortRetention.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, "old", HASH_A);
        assertTrue(old.isAcquired());
        shortRetention.markSuccess(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, "old", old.claimId(), data(1));
        ToolWriteIdempotencyStore.Claim fresh =
                store.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, "fresh", HASH_A);
        assertTrue(fresh.isAcquired());
        store.markSuccess(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, "fresh", fresh.claimId(), data(2));

        sleep(5);
        int deleted = store.purgeExpired();

        assertEquals(1, deleted);
        assertEquals(1, countRows());
    }

    // ==================== 并发 ====================

    @Test
    @DisplayName("8 线程同 token 并发认领：只有一个 ACQUIRED，表里只有一行")
    void concurrentClaimsOnlyOneAcquired() throws Exception {
        int threads = 8;
        final ToolWriteIdempotencyStore fastStore =
                new ToolWriteIdempotencyStore(jdbc, 60_000L, 60_000L, 200L);
        ExecutorService pool = Executors.newFixedThreadPool(threads);
        CountDownLatch start = new CountDownLatch(1);
        List<Future<ToolWriteIdempotencyStore.Claim>> futures = new ArrayList<>();
        try {
            for (int i = 0; i < threads; i++) {
                futures.add(pool.submit(() -> {
                    start.await();
                    return fastStore.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, HASH_A);
                }));
            }
            start.countDown();

            AtomicInteger acquired = new AtomicInteger();
            for (Future<ToolWriteIdempotencyStore.Claim> f : futures) {
                ToolWriteIdempotencyStore.Claim claim = f.get(10, TimeUnit.SECONDS);
                assertNotNull(claim);
                if (claim.isAcquired()) {
                    acquired.incrementAndGet();
                } else {
                    // 其余请求要么等到结果，要么明确 BUSY——都不会去写
                    assertFalse(claim.isAcquired());
                }
            }
            assertEquals(1, acquired.get());
            assertEquals(1, countRows());
        } finally {
            pool.shutdownNow();
        }
    }

    @Test
    @DisplayName("8 线程同 token 并发、内容混杂：只有一个落库，其余不得写成第二行")
    void concurrentConflictingClaimsNeverDoubleWrite() throws Exception {
        int threads = 8;
        final ToolWriteIdempotencyStore fastStore =
                new ToolWriteIdempotencyStore(jdbc, 60_000L, 60_000L, 200L);
        ExecutorService pool = Executors.newFixedThreadPool(threads);
        CountDownLatch start = new CountDownLatch(1);
        List<Future<ToolWriteIdempotencyStore.Claim>> futures = new ArrayList<>();
        try {
            for (int i = 0; i < threads; i++) {
                final String hash = (i % 2 == 0) ? HASH_A : HASH_B;
                futures.add(pool.submit(() -> {
                    start.await();
                    return fastStore.claim(7, ToolWriteIdempotencyStore.CONNECTOR_DIET_ADD, TOKEN, hash);
                }));
            }
            start.countDown();

            AtomicInteger acquired = new AtomicInteger();
            for (Future<ToolWriteIdempotencyStore.Claim> f : futures) {
                ToolWriteIdempotencyStore.Claim claim = f.get(10, TimeUnit.SECONDS);
                if (claim.isAcquired()) {
                    acquired.incrementAndGet();
                }
            }
            assertEquals(1, acquired.get());
            assertEquals(1, countRows(), "并发下不能出现第二行，也就不会有第二次写入");
        } finally {
            pool.shutdownNow();
        }
    }

    // ==================== 辅助 ====================

    private int countRows() {
        Integer n = jdbc.queryForObject("SELECT COUNT(*) FROM tool_write_idempotency", Integer.class);
        return n == null ? 0 : n;
    }

    private String statusOf(String connector) {
        return jdbc.queryForObject("SELECT status FROM tool_write_idempotency "
                        + "WHERE user_id = 7 AND connector = ? AND client_token = ?",
                String.class, connector, TOKEN);
    }

    private static Map<String, Object> data(int id) {
        Map<String, Object> d = new LinkedHashMap<>();
        d.put("id", id);
        return d;
    }

    private static void sleep(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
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

    private static void applyMigration(SQLiteDataSource ds) throws Exception {
        try (Connection conn = ds.getConnection()) {
            ScriptUtils.executeSqlScript(conn, new FileSystemResource(MIGRATION));
        }
    }
}
