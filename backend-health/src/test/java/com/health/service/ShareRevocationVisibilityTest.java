package com.health.service;

import com.health.entity.FamilyRelation;
import com.health.entity.ShareToken;
import com.health.entity.User;
import com.health.repository.ExerciseRecordRepository;
import com.health.repository.FamilyRelationRepository;
import com.health.repository.ShareTokenRepository;
import com.health.repository.UserRepository;
import com.health.security.AccessDenialReason;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.aop.framework.ProxyFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.annotation.AnnotationTransactionAttributeSource;
import org.springframework.transaction.interceptor.TransactionInterceptor;
import org.sqlite.SQLiteConfig;
import org.sqlite.SQLiteDataSource;

import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Types;
import java.time.LocalDateTime;
import java.util.Collections;
import java.util.Comparator;
import java.util.Map;
import java.util.Optional;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import java.util.stream.Stream;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

/**
 * 分享撤权：读取中途撤权的<b>跨事务可见性</b>（真实 SQLite + WAL）。
 *
 * <p>为什么单开一个测试类：{@code ShareRevocationTest} 用 Mockito 桩关系仓库，
 * 桩不模拟事务隔离，所以"读前查一次、读后再查一次"在桩里必然看到最新状态。
 * 但生产库里 {@code journal_mode=wal}：同一事务从第一次读开始就固定了快照，
 * 期间别人提交的撤权在<b>同一个事务内</b>再查也看不到。</p>
 *
 * <p>本用例用真实 SQLite/WAL + 真实事务管理器 + Spring 事务拦截器代理
 * （与 {@code @Transactional} 在生产的生效方式一致）复刻生产形态：在取数阶段
 * 阻塞，另一个连接提交撤权后再放行，断言第二次复查必须看到撤权并拒绝。</p>
 *
 * <p>若 {@code view()} 被加回 {@code @Transactional}，本用例会失败：第二次复查
 * 看不到撤权，事务末尾的审计写还会抛 {@code SQLITE_BUSY_SNAPSHOT}。</p>
 */
@DisplayName("分享撤权：读取中途撤权的跨事务可见性（真实 SQLite/WAL）")
class ShareRevocationVisibilityTest {

    private static final int OWNER = 1;
    private static final int SUBJECT = 7;
    private static final int RELATION_ID = 100;
    private static final String RAW_TOKEN = "r06-visibility-raw-token";

    private Path tempDir;
    private SQLiteDataSource dataSource;
    private JdbcTemplate jdbc;
    private DataSourceTransactionManager transactionManager;
    private ShareService shareService;

    private final CountDownLatch payloadEntered = new CountDownLatch(1);
    private final CountDownLatch revokeCommitted = new CountDownLatch(1);

    @BeforeEach
    void setUp() throws Exception {
        tempDir = Files.createTempDirectory("share-visibility-");
        dataSource = newDataSource(tempDir.resolve("health.db"));
        jdbc = new JdbcTemplate(dataSource);
        transactionManager = new DataSourceTransactionManager(dataSource);

        jdbc.execute("CREATE TABLE share_token ("
                + "id INTEGER PRIMARY KEY,"
                + "token_hash TEXT NOT NULL UNIQUE,"
                + "owner_user_id INTEGER NOT NULL,"
                + "subject_user_id INTEGER NOT NULL,"
                + "scopes TEXT NOT NULL,"
                + "note TEXT,"
                + "expires_at TEXT NOT NULL,"
                + "revoked INTEGER NOT NULL DEFAULT 0,"
                + "access_count INTEGER NOT NULL DEFAULT 0,"
                + "last_accessed_at TEXT,"
                + "created_at TEXT)");
        jdbc.execute("CREATE TABLE family_relation ("
                + "relation_id INTEGER PRIMARY KEY,"
                + "guardian_id INTEGER NOT NULL,"
                + "ward_id INTEGER NOT NULL,"
                + "status TEXT NOT NULL,"
                + "created_at TEXT,"
                + "UNIQUE (guardian_id, ward_id))");
        jdbc.update("INSERT INTO family_relation (relation_id, guardian_id, ward_id, status) "
                + "VALUES (?, ?, ?, 'confirmed')", RELATION_ID, OWNER, SUBJECT);
        jdbc.update("INSERT INTO share_token (id, token_hash, owner_user_id, subject_user_id, "
                        + "scopes, note, expires_at, revoked, access_count, created_at) "
                        + "VALUES (1, ?, ?, ?, 'exercise_summary', '', ?, 0, 0, ?)",
                ShareService.sha256Hex(RAW_TOKEN), OWNER, SUBJECT,
                LocalDateTime.now().plusHours(1).toString(), LocalDateTime.now().toString());

        ShareService target = new ShareService(
                shareTokenRepository(), userRepository(), exerciseRecordRepository(),
                new FamilyRelationService(familyRelationRepository(), userRepository()));
        // 用 Spring 的事务拦截器把 @Transactional 的生效方式原样搬到测试里
        ProxyFactory proxyFactory = new ProxyFactory(target);
        proxyFactory.setProxyTargetClass(true);
        proxyFactory.addAdvice(new TransactionInterceptor(
                transactionManager, new AnnotationTransactionAttributeSource()));
        this.shareService = (ShareService) proxyFactory.getProxy();
    }

    @AfterEach
    void tearDown() throws Exception {
        if (tempDir != null && Files.exists(tempDir)) {
            try (Stream<Path> paths = Files.walk(tempDir)) {
                paths.sorted(Comparator.reverseOrder()).forEach(p -> {
                    try {
                        Files.deleteIfExists(p);
                    } catch (Exception ignored) {
                        // 临时目录清理失败不影响断言
                    }
                });
            }
        }
    }

    @Test
    @DisplayName("取数期间另一个连接提交撤权：第二次复查必须看到并拒绝，不返回数据、不计数")
    void revokeCommittedDuringReadIsVisibleToFinalCheck() throws Exception {
        AtomicReference<Map<String, Object>> returned = new AtomicReference<>();
        AtomicReference<Throwable> thrown = new AtomicReference<>();

        Thread reader = new Thread(() -> {
            try {
                returned.set(shareService.view(RAW_TOKEN));
            } catch (Throwable t) {
                thrown.set(t);
            }
        }, "share-view");
        reader.start();

        assertTrue(payloadEntered.await(10, TimeUnit.SECONDS), "取数阶段应已进入");
        // 另一个连接（独立事务）提交解除代管
        jdbc.update("UPDATE family_relation SET status = 'rejected' WHERE relation_id = ?", RELATION_ID);
        assertEquals("rejected",
                jdbc.queryForObject("SELECT status FROM family_relation WHERE relation_id = ?",
                        String.class, RELATION_ID));
        revokeCommitted.countDown();
        reader.join(10000);

        Throwable error = thrown.get();
        assertNull(returned.get(), "撤权已提交，不能再返回数据块");
        assertNotNull(error, "撤权已提交，第二次复查应抛拒绝");
        assertInstanceOf(ShareService.ShareAccessDeniedException.class, error);
        assertEquals(AccessDenialReason.RELATION_REVOKED,
                ((ShareService.ShareAccessDeniedException) error).getReason());
        assertEquals(0, accessCount(), "被拒绝的读取不应计入访问审计");
        assertNull(lastAccessedAt());
    }

    // ------------------------------------------------------------------
    // 真实 SQLite 之上的仓库桩（保持 ShareService 调用链不变）
    // ------------------------------------------------------------------

    private ShareTokenRepository shareTokenRepository() {
        ShareTokenRepository repo = mock(ShareTokenRepository.class);
        when(repo.findByTokenHash(anyString())).thenAnswer(inv -> {
            String hash = inv.getArgument(0);
            java.util.List<ShareToken> rows = jdbc.query(
                    "SELECT id, token_hash, owner_user_id, subject_user_id, scopes, note, expires_at, "
                            + "revoked, access_count, last_accessed_at, created_at "
                            + "FROM share_token WHERE token_hash = ?",
                    new Object[]{hash}, new int[]{Types.VARCHAR},
                    (rs, rowNum) -> {
                        ShareToken st = new ShareToken();
                        st.setId(rs.getInt("id"));
                        st.setTokenHash(rs.getString("token_hash"));
                        st.setOwnerUserId(rs.getInt("owner_user_id"));
                        st.setSubjectUserId(rs.getInt("subject_user_id"));
                        st.setScopes(rs.getString("scopes"));
                        st.setNote(rs.getString("note"));
                        st.setExpiresAt(LocalDateTime.parse(rs.getString("expires_at")));
                        st.setRevoked(rs.getInt("revoked") == 1);
                        st.setAccessCount(rs.getInt("access_count"));
                        String last = rs.getString("last_accessed_at");
                        st.setLastAccessedAt(last == null ? null : LocalDateTime.parse(last));
                        String created = rs.getString("created_at");
                        st.setCreatedAt(created == null ? null : LocalDateTime.parse(created));
                        return st;
                    });
            return rows.isEmpty() ? Optional.<ShareToken>empty() : Optional.of(rows.get(0));
        });
        when(repo.save(any(ShareToken.class))).thenAnswer(inv -> {
            ShareToken st = inv.getArgument(0);
            jdbc.update("UPDATE share_token SET revoked = ?, access_count = ?, last_accessed_at = ? WHERE id = ?",
                    new Object[]{Boolean.TRUE.equals(st.getRevoked()) ? 1 : 0,
                            st.getAccessCount(),
                            st.getLastAccessedAt() == null ? null : st.getLastAccessedAt().toString(),
                            st.getId()},
                    new int[]{Types.INTEGER, Types.INTEGER, Types.VARCHAR, Types.INTEGER});
            return st;
        });
        return repo;
    }

    private UserRepository userRepository() {
        UserRepository repo = mock(UserRepository.class);
        when(repo.findById(anyInt())).thenAnswer(inv -> {
            int id = inv.getArgument(0);
            User u = new User();
            u.setUserId(id);
            u.setUsername("user-" + id);
            return Optional.of(u);
        });
        return repo;
    }

    /** 取数阶段阻塞：第 1 次复查已通过、数据还没返回，此时主线程提交撤权。 */
    private ExerciseRecordRepository exerciseRecordRepository() {
        ExerciseRecordRepository repo = mock(ExerciseRecordRepository.class);
        when(repo.findByUserIdAndRecordDateBetweenOrderByRecordDateDesc(anyInt(), any(), any()))
                .thenAnswer(inv -> {
                    payloadEntered.countDown();
                    revokeCommitted.await(10, TimeUnit.SECONDS);
                    return Collections.emptyList();
                });
        return repo;
    }

    private FamilyRelationRepository familyRelationRepository() {
        FamilyRelationRepository repo = mock(FamilyRelationRepository.class);
        when(repo.existsByGuardianIdAndWardIdAndStatus(anyInt(), anyInt(), anyString()))
                .thenAnswer(inv -> {
                    Integer n = jdbc.queryForObject(
                            "SELECT COUNT(*) FROM family_relation WHERE guardian_id = ? AND ward_id = ? AND status = ?",
                            Integer.class, inv.getArgument(0), inv.getArgument(1), inv.getArgument(2));
                    return n != null && n > 0;
                });
        when(repo.findByGuardianIdAndWardId(anyInt(), anyInt())).thenAnswer(inv -> {
            java.util.List<FamilyRelation> rows = jdbc.query(
                    "SELECT relation_id, guardian_id, ward_id, status FROM family_relation "
                            + "WHERE guardian_id = ? AND ward_id = ?",
                    new Object[]{inv.getArgument(0), inv.getArgument(1)},
                    new int[]{Types.INTEGER, Types.INTEGER},
                    (rs, rowNum) -> {
                        FamilyRelation r = new FamilyRelation();
                        r.setRelationId(rs.getInt("relation_id"));
                        r.setGuardianId(rs.getInt("guardian_id"));
                        r.setWardId(rs.getInt("ward_id"));
                        r.setStatus(rs.getString("status"));
                        return r;
                    });
            return rows.isEmpty() ? Optional.<FamilyRelation>empty() : Optional.of(rows.get(0));
        });
        return repo;
    }

    private int accessCount() {
        Integer n = jdbc.queryForObject("SELECT access_count FROM share_token WHERE id = 1", Integer.class);
        return n == null ? 0 : n;
    }

    private String lastAccessedAt() {
        return jdbc.queryForObject("SELECT last_accessed_at FROM share_token WHERE id = 1", String.class);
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
