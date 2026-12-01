package com.health.service;

import com.health.entity.ExerciseRecord;
import com.health.entity.ShareToken;
import com.health.entity.User;
import com.health.repository.ExerciseRecordRepository;
import com.health.repository.ShareTokenRepository;
import com.health.repository.UserRepository;
import com.health.security.SubjectRelationGateway;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.mockito.Mock;
import org.mockito.MockitoAnnotations;

import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.Mockito.*;

/**
 * G-4 健康数据分享：不可反查 / 限期 / 范围 / 脱敏 / 撤销 / 审计 六条不变量。
 *
 * 这些断言就是"加密协作网络"能成立的最小证据集：任何一条失守，
 * 分享链接都会变成一条"泄漏通道"。
 */
@DisplayName("健康数据分享服务测试")
class ShareServiceTest {

    @Mock
    private ShareTokenRepository shareTokenRepository;
    @Mock
    private UserRepository userRepository;
    @Mock
    private ExerciseRecordRepository exerciseRecordRepository;
    @Mock
    private SubjectRelationGateway relationGateway;

    private ShareService service;

    @BeforeEach
    void setUp() {
        MockitoAnnotations.openMocks(this);
        service = new ShareService(shareTokenRepository, userRepository,
                exerciseRecordRepository, relationGateway);
        when(shareTokenRepository.save(any(ShareToken.class))).thenAnswer(inv -> {
            ShareToken st = inv.getArgument(0);
            if (st.getId() == null) st.setId(1);
            return st;
        });
    }

    private User user(int id, String name, int age) {
        User u = new User();
        u.setUserId(id);
        u.setUsername(name);
        u.setAge(age);
        u.setGender("女");
        u.setHeight(162.0);
        u.setWeight(55.0);
        u.setCrowdType("普通人");
        u.setAllergicFoods("花生");
        u.setDietaryRestrictions("少油");
        return u;
    }

    // ---------------- 创建 ----------------

    @Test
    @DisplayName("创建：库中只存 SHA-256 哈希，原文只出现在响应里")
    void createStoresOnlyHash() {
        when(userRepository.findById(7)).thenReturn(Optional.of(user(7, "张三", 34)));
        Map<String, Object> out = service.create(7, 7, Arrays.asList("profile_basic"), 24, "给张医生");

        String raw = (String) out.get("token");
        assertNotNull(raw);
        assertTrue(raw.length() >= 40, "256bit 令牌编码后应有足够长度");

        ArgumentCaptor<ShareToken> cap = ArgumentCaptor.forClass(ShareToken.class);
        verify(shareTokenRepository).save(cap.capture());
        ShareToken saved = cap.getValue();
        assertEquals(ShareService.sha256Hex(raw), saved.getTokenHash());
        assertNotEquals(raw, saved.getTokenHash(), "原文绝不能落库");
        assertEquals(64, saved.getTokenHash().length(), "SHA-256 hex 长度");
        assertFalse(out.containsKey("tokenHash"));
        assertEquals("/api/share/view?token=" + raw, out.get("viewUrl"));
    }

    @Test
    @DisplayName("创建：范围白名单过滤非法值，全非法则拒绝")
    void createFiltersScopes() {
        when(userRepository.findById(7)).thenReturn(Optional.of(user(7, "张三", 34)));
        Map<String, Object> out = service.create(7, 7,
                Arrays.asList("profile_basic", "hack_all", "body_metrics"), 24, null);
        assertEquals(Arrays.asList("profile_basic", "body_metrics"), out.get("scopes"));

        assertThrows(ShareService.ShareInvalidException.class,
                () -> service.create(7, 7, Collections.singletonList("hack_all"), 24, null));
        assertThrows(ShareService.ShareInvalidException.class,
                () -> service.create(7, 7, Collections.emptyList(), 24, null));
    }

    @Test
    @DisplayName("创建：期限钳制在 1~720 小时")
    void createClampsTtl() {
        when(userRepository.findById(7)).thenReturn(Optional.of(user(7, "张三", 34)));
        assertThrows(ShareService.ShareInvalidException.class,
                () -> service.create(7, 7, Arrays.asList("profile_basic"), 0, null));
        assertThrows(ShareService.ShareInvalidException.class,
                () -> service.create(7, 7, Arrays.asList("profile_basic"), 721, null));
        assertDoesNotThrow(
                () -> service.create(7, 7, Arrays.asList("profile_basic"), 720, null));
    }

    @Test
    @DisplayName("创建：被分享用户不存在 → 拒绝")
    void createRejectsMissingSubject() {
        when(userRepository.findById(99)).thenReturn(Optional.empty());
        assertThrows(ShareService.ShareInvalidException.class,
                () -> service.create(7, 99, Arrays.asList("profile_basic"), 24, null));
    }

    // ---------------- 查看 ----------------

    private ShareToken activeToken(String scopes) {
        ShareToken st = new ShareToken();
        st.setId(1);
        st.setTokenHash(ShareService.sha256Hex("tok-abc"));
        st.setOwnerUserId(7);
        st.setSubjectUserId(7);
        st.setScopes(scopes);
        st.setExpiresAt(LocalDateTime.now().plusHours(1));
        st.setRevoked(false);
        st.setAccessCount(0);
        when(shareTokenRepository.findByTokenHash(ShareService.sha256Hex("tok-abc")))
                .thenReturn(Optional.of(st));
        return st;
    }

    @Test
    @DisplayName("查看：姓名打星、年龄转区间、不含 user_id/账号")
    void viewMasksSensitiveFields() {
        activeToken("profile_basic");
        when(userRepository.findById(7)).thenReturn(Optional.of(user(7, "张三", 34)));

        Map<String, Object> out = service.view("tok-abc");
        @SuppressWarnings("unchecked")
        Map<String, Object> profile = (Map<String, Object>) ((Map<String, Object>) out.get("data")).get("profile");
        assertEquals("张**", profile.get("display_name"));
        assertEquals("30-39", profile.get("age_band"));
        assertFalse(profile.containsKey("username"));
        assertFalse(profile.containsKey("user_id"));
        assertFalse(profile.containsKey("age"), "精确年龄不应出现");
        assertEquals(Boolean.TRUE, profile.get("marked_sensitive"));
    }

    @Test
    @DisplayName("查看：只返回被授权的数据块（范围隔离）")
    void viewRespectsScopes() {
        activeToken("body_metrics");
        when(userRepository.findById(7)).thenReturn(Optional.of(user(7, "张三", 34)));

        @SuppressWarnings("unchecked")
        Map<String, Object> data = (Map<String, Object>) service.view("tok-abc").get("data");
        assertTrue(data.containsKey("body_metrics"));
        assertFalse(data.containsKey("profile"), "未授权范围不得出现");
        assertFalse(data.containsKey("exercise_summary"));
        @SuppressWarnings("unchecked")
        Map<String, Object> m = (Map<String, Object>) data.get("body_metrics");
        assertEquals(Math.round(55.0 / 1.62 / 1.62 * 10) / 10.0, m.get("bmi"));
    }

    @Test
    @DisplayName("查看：运动汇总只给聚合，不含逐条记录")
    void viewExerciseSummaryAggregatesOnly() {
        activeToken("exercise_summary");
        when(userRepository.findById(7)).thenReturn(Optional.of(user(7, "张三", 34)));
        ExerciseRecord r1 = new ExerciseRecord();
        r1.setDurationMin(30);
        ExerciseRecord r2 = new ExerciseRecord();
        r2.setDurationMin(45);
        when(exerciseRecordRepository
                .findByUserIdAndRecordDateBetweenOrderByRecordDateDesc(anyInt(), any(LocalDate.class), any(LocalDate.class)))
                .thenReturn(Arrays.asList(r1, r2));

        @SuppressWarnings("unchecked")
        Map<String, Object> s = (Map<String, Object>)
                ((Map<String, Object>) service.view("tok-abc").get("data")).get("exercise_summary");
        assertEquals(2, s.get("sessions"));
        assertEquals(75, s.get("total_minutes"));
        assertEquals(false, s.get("detail_included"));
        assertFalse(s.containsKey("records"));
    }

    @Test
    @DisplayName("查看：过期 / 已撤销 / 无效令牌分别拒绝")
    void viewRejectsDeadTokens() {
        ShareToken expired = activeToken("profile_basic");
        expired.setExpiresAt(LocalDateTime.now().minusSeconds(1));
        ShareService.ShareInvalidException e1 = assertThrows(
                ShareService.ShareInvalidException.class, () -> service.view("tok-abc"));
        assertTrue(e1.getMessage().contains("过期"));

        ShareToken revoked = activeToken("profile_basic");
        revoked.setRevoked(true);
        ShareService.ShareInvalidException e2 = assertThrows(
                ShareService.ShareInvalidException.class, () -> service.view("tok-abc"));
        assertTrue(e2.getMessage().contains("撤销"));

        when(shareTokenRepository.findByTokenHash(any())).thenReturn(Optional.empty());
        assertThrows(ShareService.ShareInvalidException.class, () -> service.view("nope"));
        assertThrows(ShareService.ShareInvalidException.class, () -> service.view("  "));
    }

    @Test
    @DisplayName("查看：访问审计累加（count + last_accessed_at）")
    void viewAuditsAccess() {
        ShareToken st = activeToken("profile_basic");
        when(userRepository.findById(7)).thenReturn(Optional.of(user(7, "张三", 34)));

        service.view("tok-abc");
        service.view("tok-abc");
        assertEquals(2, st.getAccessCount());
        assertNotNull(st.getLastAccessedAt());
    }

    // ---------------- 列表 / 撤销 ----------------

    @Test
    @DisplayName("列表：不含令牌与哈希")
    void listMineHasNoSecret() {
        ShareToken st = activeToken("profile_basic");
        when(shareTokenRepository.findByOwnerUserIdOrderByCreatedAtDesc(7))
                .thenReturn(Collections.singletonList(st));
        List<Map<String, Object>> out = service.listMine(7);
        assertEquals(1, out.size());
        assertFalse(out.get(0).containsKey("token"));
        assertFalse(out.get(0).containsKey("tokenHash"));
        assertEquals(0, out.get(0).get("access_count"));
    }

    @Test
    @DisplayName("撤销：只有创建者能撤销；撤销后立即失效")
    void revokeOwnershipAndEffect() {
        ShareToken st = activeToken("profile_basic");
        when(shareTokenRepository.findById(1)).thenReturn(Optional.of(st));

        assertThrows(ShareService.ShareInvalidException.class, () -> service.revoke(8, 1));
        assertFalse(Boolean.TRUE.equals(st.getRevoked()), "越权撤销不得生效");

        service.revoke(7, 1);
        assertTrue(Boolean.TRUE.equals(st.getRevoked()));
        when(userRepository.findById(7)).thenReturn(Optional.of(user(7, "张三", 34)));
        assertThrows(ShareService.ShareInvalidException.class, () -> service.view("tok-abc"));
    }

    // ---------------- 工具函数 ----------------

    @Test
    @DisplayName("脱敏工具：姓名与年龄区间")
    void maskingHelpers() {
        assertEquals("张**", ShareService.maskName("张三"));
        assertEquals("欧**", ShareService.maskName("欧阳娜娜"));
        assertEquals("李*", ShareService.maskName("李"));
        assertEquals("匿名用户", ShareService.maskName(null));
        assertEquals("匿名用户", ShareService.maskName("  "));
        assertEquals("30-39", ShareService.ageBand(34));
        assertEquals("0-9", ShareService.ageBand(0));
        assertEquals("150-159", ShareService.ageBand(150));
        assertEquals("未知", ShareService.ageBand(null));
    }

    @Test
    @DisplayName("哈希：确定性 + 已知向量")
    void hashIsDeterministic() {
        assertEquals(ShareService.sha256Hex("abc"),
                "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
        assertEquals(ShareService.sha256Hex("abc"), ShareService.sha256Hex("abc"));
        assertNotEquals(ShareService.sha256Hex("abc"), ShareService.sha256Hex("abd"));
    }
}
