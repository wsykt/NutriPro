package com.health.service;

import com.health.entity.ExerciseRecord;
import com.health.entity.ShareToken;
import com.health.entity.User;
import com.health.repository.ExerciseRecordRepository;
import com.health.repository.ShareTokenRepository;
import com.health.repository.UserRepository;
import com.health.security.AccessAction;
import com.health.security.AccessDenialReason;
import com.health.security.SubjectAccessDecision;
import com.health.security.SubjectAccessPolicy;
import com.health.security.SubjectRelationGateway;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.*;

/**
 * 健康数据分享（G-4 加密协作网络最小闭环）。
 *
 * <p>核心不变量（全部有测试钉死）：</p>
 * <ol>
 *   <li><b>令牌不可反查</b>：只存 SHA-256 哈希，原文仅在创建响应出现一次；</li>
 *   <li><b>限期</b>：过期即失效（HTTP 410），撤销立即失效；</li>
 *   <li><b>范围白名单</b>：只返回被授权的数据块，其余字段一律不出现；</li>
 *   <li><b>脱敏</b>：姓名打星、年龄转区间、不含 user_id / 账号 / 密码；</li>
 *   <li><b>访问审计</b>：每次查看累加 access_count 并记 last_accessed_at。</li>
 * </ol>
 *
 * <p>这里**不引入加密算法自研**：令牌是随机数（SecureRandom 256bit），
 * 存储用标准 SHA-256。自研加密是安全反模式；真正的传输加密由 HTTPS 承担。</p>
 *
 * <p><b>2026-11-14 补第 6 条不变量</b>：代管人代分享的链接在<b>读取时</b>复查
 * 当前关系。创建时通过 {@code EXPORT} 判定只说明"那一刻有权"，不能说明
 * "以后每次打开都有权"——否则解除代管后，之前发出去的链接仍是一条后门。
 * 复查依据是令牌上已有的 {@code ownerUserId} / {@code subjectUserId}
 * （即创建时的授权快照），不需要改表；本人分享（owner == subject）不查关系。</p>
 */
@Slf4j
@Service
public class ShareService {

    /** 允许分享的数据范围（白名单）。新增范围必须同时在 buildPayload 里实现。 */
    public static final List<String> ALLOWED_SCOPES =
            Arrays.asList("profile_basic", "body_metrics", "exercise_summary");

    /** 期限上限：30 天（更长的长期共享应有账号体系，而不是分享链接）。 */
    private static final int MAX_TTL_HOURS = 24 * 30;
    private static final int DEFAULT_TTL_HOURS = 24;
    /** 令牌字节数：32 字节 = 256 bit 熵。 */
    private static final int TOKEN_BYTES = 32;

    /** 令牌本身不可用（无效/过期/已撤销）：HTTP 410。 */
    public static class ShareInvalidException extends RuntimeException {
        public ShareInvalidException(String msg) { super(msg); }
    }

    /**
     * 链接本身有效，但<b>分享者的授权已失效</b>：HTTP 403（授权查询不可用时 503）。
     *
     * <p>必须与 {@link ShareInvalidException} 分开：前者是"链接没了"，
     * 这里是"链接还在，但发链接的人此刻已无权代表数据主人分享"。
     * 压成同一个 410 会让用户以为链接过期、反复找分享者要新链接；折成 500
     * 则会掩盖一次真实的授权拒绝。</p>
     */
    public static class ShareAccessDeniedException extends RuntimeException {
        private static final long serialVersionUID = 1L;

        private final AccessDenialReason reason;

        public ShareAccessDeniedException(AccessDenialReason reason) {
            super(messageFor(reason));
            this.reason = reason;
        }

        public AccessDenialReason getReason() { return reason; }

        private static String messageFor(AccessDenialReason reason) {
            if (reason == null) return "分享链接不可用";
            switch (reason) {
                case RELATION_REVOKED:
                    return "分享者的授权已失效（代管关系已解除），链接不再可用";
                case RELATION_PENDING:
                    return "分享者的授权尚未生效，链接暂不可用";
                case LOOKUP_UNAVAILABLE:
                    return "暂时无法校验分享授权，请稍后重试";
                case ACTION_NOT_IN_SCOPE:
                    return "分享者的授权范围不包含导出，链接不再可用";
                default:
                    return "分享者已无权分享该用户的数据，链接不再可用";
            }
        }
    }

    private final ShareTokenRepository shareTokenRepository;
    private final UserRepository userRepository;
    private final ExerciseRecordRepository exerciseRecordRepository;
    /** 关系查询（代分享链接读取时复查授权用）；除本人分享外不可为 null。 */
    private final SubjectRelationGateway relationGateway;
    private final SecureRandom random = new SecureRandom();

    public ShareService(ShareTokenRepository shareTokenRepository,
                        UserRepository userRepository,
                        ExerciseRecordRepository exerciseRecordRepository,
                        SubjectRelationGateway relationGateway) {
        this.shareTokenRepository = shareTokenRepository;
        this.userRepository = userRepository;
        this.exerciseRecordRepository = exerciseRecordRepository;
        this.relationGateway = relationGateway;
    }

    // ------------------------------------------------------------------
    // 创建
    // ------------------------------------------------------------------

    @Transactional
    public Map<String, Object> create(Integer ownerUserId, Integer subjectUserId,
                                      List<String> scopes, Integer ttlHours, String note) {
        if (ownerUserId == null) {
            throw new ShareInvalidException("缺少创建者");
        }
        int subject = subjectUserId != null ? subjectUserId : ownerUserId;

        List<String> cleanScopes = normalizeScopes(scopes);
        if (cleanScopes.isEmpty()) {
            throw new ShareInvalidException("至少选择一个分享范围");
        }
        int ttl = ttlHours == null ? DEFAULT_TTL_HOURS : ttlHours;
        if (ttl <= 0 || ttl > MAX_TTL_HOURS) {
            throw new ShareInvalidException("有效期必须在 1~" + MAX_TTL_HOURS + " 小时之间");
        }
        if (userRepository.findById(subject).orElse(null) == null) {
            throw new ShareInvalidException("被分享用户不存在");
        }

        String rawToken = generateToken();
        ShareToken st = new ShareToken();
        st.setTokenHash(sha256Hex(rawToken));
        st.setOwnerUserId(ownerUserId);
        st.setSubjectUserId(subject);
        st.setScopes(String.join(",", cleanScopes));
        st.setNote(note == null ? "" : truncate(note.trim(), 100));
        st.setExpiresAt(LocalDateTime.now().plusHours(ttl));
        ShareToken saved = shareTokenRepository.save(st);
        log.info("创建健康数据分享: id={} owner={} subject={} scopes={} ttl={}h",
                saved.getId(), ownerUserId, subject, cleanScopes, ttl);

        Map<String, Object> out = describe(saved);
        // 原文令牌只在这一次响应里出现 —— 服务端不可反查（库里只有哈希）
        out.put("token", rawToken);
        out.put("viewUrl", "/api/share/view?token=" + rawToken);
        return out;
    }

    // ------------------------------------------------------------------
    // 查看（公开端点，凭令牌）
    // ------------------------------------------------------------------

    /**
     * 凭令牌查看分享内容。
     *
     * <p><b>刻意不加 {@code @Transactional}</b>：这里既有"读后复查授权"，
     * 又有一次审计写（access_count）。生产库是 SQLite 且 {@code journal_mode=wal}，
     * 一个横跨整个方法的读事务会在第一次 SELECT 时固定快照——之后别人提交的
     * 撤权在同一个事务里再查也看不到（第二次复查变成空操作）；而事务末尾的
     * 审计 UPDATE 又会因为快照过期抛 {@code SQLITE_BUSY_SNAPSHOT}，把本该
     * 403 的请求变成 500。让每次仓库调用各自成事务，两次复查都读最新提交，
     * 审计写也从新快照开始。真实 SQLite/WAL 用
     * {@code ShareRevocationVisibilityTest} 钉死。</p>
     */
    public Map<String, Object> view(String rawToken) {
        if (rawToken == null || rawToken.trim().isEmpty()) {
            throw new ShareInvalidException("缺少分享令牌");
        }
        ShareToken st = shareTokenRepository.findByTokenHash(sha256Hex(rawToken.trim()))
                .orElseThrow(() -> new ShareInvalidException("分享链接无效"));
        LocalDateTime now = LocalDateTime.now();
        if (!st.isActive(now)) {
            throw new ShareInvalidException(
                    Boolean.TRUE.equals(st.getRevoked()) ? "分享已被撤销" : "分享已过期");
        }

        User subject = userRepository.findById(st.getSubjectUserId()).orElse(null);
        if (subject == null) {
            throw new ShareInvalidException("被分享用户不存在");
        }

        // 代管人代分享的链接：读取时复查此刻的授权，而不是相信创建时的结论。
        // 本人分享（owner == subject）不依赖任何关系，保持原语义。
        boolean delegated = requiresRelationRecheck(st);
        if (delegated) {
            requireSharerStillAuthorized(st);
        }

        List<String> scopes = Arrays.asList(st.getScopes().split(","));
        // 先取数，再复查一次：取数期间若关系被解除，刚取到的数据也不能返回。
        // 两次复查都必须是独立事务（本方法无 @Transactional），否则 SQLite/WAL
        // 的读快照会让第二次复查读到旧状态——见方法头注释与
        // ShareRevocationVisibilityTest。
        Map<String, Object> data = buildPayload(subject, scopes);
        if (delegated) {
            requireSharerStillAuthorized(st);
        }

        // 访问审计：只有真正要返回数据时才计数（被拒绝的读取不是"访问成功"）
        st.setAccessCount((st.getAccessCount() == null ? 0 : st.getAccessCount()) + 1);
        st.setLastAccessedAt(now);
        shareTokenRepository.save(st);

        Map<String, Object> out = new LinkedHashMap<>();
        out.put("scopes", scopes);
        out.put("expires_at", st.getExpiresAt().toString());
        out.put("data", data);
        return out;
    }

    /** 令牌记录了"谁替谁分享"（创建时的授权快照）；不是本人分享就需要复查。 */
    private boolean requiresRelationRecheck(ShareToken st) {
        return !Objects.equals(st.getOwnerUserId(), st.getSubjectUserId());
    }

    /**
     * 复查分享者当前是否仍有权对该 subject 执行 {@code EXPORT}。
     *
     * <p>复用 {@link SubjectAccessPolicy} 的唯一判定：已确认代管才放行，
     * pending / rejected / 无关 / 查询故障都拒绝，且原因可区分。这里不改
     * 矩阵语义，只把"读取分享"接到矩阵上。</p>
     */
    private void requireSharerStillAuthorized(ShareToken st) {
        SubjectAccessDecision decision = SubjectAccessPolicy.decide(
                st.getOwnerUserId(), st.getSubjectUserId(), AccessAction.EXPORT, relationGateway);
        if (!decision.isAllowed()) {
            log.info("分享读取被拒: shareId={} owner={} subject={} reason={}",
                    st.getId(), st.getOwnerUserId(), st.getSubjectUserId(), decision.getReason());
            throw new ShareAccessDeniedException(decision.getReason());
        }
    }

    // ------------------------------------------------------------------
    // 列表 / 撤销（仅创建者）
    // ------------------------------------------------------------------

    public List<Map<String, Object>> listMine(Integer ownerUserId) {
        List<Map<String, Object>> out = new ArrayList<>();
        for (ShareToken st : shareTokenRepository.findByOwnerUserIdOrderByCreatedAtDesc(ownerUserId)) {
            out.add(describe(st));
        }
        return out;
    }

    @Transactional
    public Map<String, Object> revoke(Integer ownerUserId, Integer id) {
        ShareToken st = shareTokenRepository.findById(id).orElse(null);
        if (st == null) {
            throw new ShareInvalidException("分享不存在");
        }
        if (!Objects.equals(st.getOwnerUserId(), ownerUserId)) {
            throw new ShareInvalidException("无权撤销他人的分享");
        }
        st.setRevoked(true);
        shareTokenRepository.save(st);
        log.info("撤销健康数据分享: id={} owner={}", id, ownerUserId);
        return describe(st);
    }

    // ------------------------------------------------------------------
    // 脱敏与载荷
    // ------------------------------------------------------------------

    /** 姓名脱敏：保留首字，其余打星（单字姓名保留原样会泄露全部信息，故补星）。 */
    static String maskName(String name) {
        if (name == null) return "匿名用户";
        String n = name.trim();
        if (n.isEmpty()) return "匿名用户";   // 纯空白与 null 同等处理（trim 后为空）
        if (n.length() == 1) return n + "*";
        return n.substring(0, 1) + "**";
    }

    /** 年龄转区间（10 岁一档），避免精确年龄成为可识别信息。 */
    static String ageBand(Integer age) {
        if (age == null || age < 0) return "未知";
        int lower = (age / 10) * 10;
        return lower + "-" + (lower + 9);
    }

    private Map<String, Object> buildPayload(User u, List<String> scopes) {
        Map<String, Object> data = new LinkedHashMap<>();
        if (scopes.contains("profile_basic")) {
            Map<String, Object> p = new LinkedHashMap<>();
            p.put("display_name", maskName(u.getUsername()));
            p.put("gender", u.getGender());
            p.put("age_band", ageBand(u.getAge()));
            p.put("crowd_type", u.getCrowdType());
            // 过敏/忌口属医疗安全信息，给医生看是这类分享的主要目的；
            // 用 marked_sensitive 显式标注，前端可高亮提示"含敏感健康信息"。
            p.put("allergic_foods", nullToEmpty(u.getAllergicFoods()));
            p.put("dietary_restrictions", nullToEmpty(u.getDietaryRestrictions()));
            p.put("marked_sensitive", true);
            data.put("profile", p);
        }
        if (scopes.contains("body_metrics")) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("height_cm", u.getHeight());
            m.put("weight_kg", u.getWeight());
            m.put("bmi", bmiOf(u.getHeight(), u.getWeight()));
            data.put("body_metrics", m);
        }
        if (scopes.contains("exercise_summary")) {
            data.put("exercise_summary", buildExerciseSummary(u.getUserId()));
        }
        return data;
    }

    private Map<String, Object> buildExerciseSummary(Integer userId) {
        LocalDate end = LocalDate.now();
        LocalDate start = end.minusDays(29);
        Map<String, Object> s = new LinkedHashMap<>();
        List<ExerciseRecord> records =
                exerciseRecordRepository.findByUserIdAndRecordDateBetweenOrderByRecordDateDesc(
                        userId, start, end);
        int totalMin = 0;
        for (ExerciseRecord r : records) {
            if (r.getDurationMin() != null) totalMin += r.getDurationMin();
        }
        s.put("window_days", 30);
        s.put("sessions", records.size());
        s.put("total_minutes", totalMin);
        // 只给汇总，不给逐条记录（逐条含备注等自由文本，属高敏感内容）
        s.put("detail_included", false);
        return s;
    }

    private static Double bmiOf(Double heightCm, Double weightKg) {
        if (heightCm == null || weightKg == null || heightCm <= 0) return null;
        double m = heightCm / 100.0;
        return Math.round(weightKg / (m * m) * 10.0) / 10.0;
    }

    private List<String> normalizeScopes(List<String> scopes) {
        List<String> out = new ArrayList<>();
        if (scopes == null) return out;
        for (String s : scopes) {
            if (s == null) continue;
            String v = s.trim();
            if (ALLOWED_SCOPES.contains(v) && !out.contains(v)) out.add(v);
        }
        return out;
    }

    /** 对外描述（不含令牌原文，也不含哈希）。 */
    private Map<String, Object> describe(ShareToken st) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("id", st.getId());
        m.put("scopes", Arrays.asList(st.getScopes().split(",")));
        m.put("note", st.getNote());
        m.put("created_at", st.getCreatedAt() == null ? null : st.getCreatedAt().toString());
        m.put("expires_at", st.getExpiresAt() == null ? null : st.getExpiresAt().toString());
        m.put("revoked", Boolean.TRUE.equals(st.getRevoked()));
        m.put("expired", st.getExpiresAt() != null && !st.getExpiresAt().isAfter(LocalDateTime.now()));
        m.put("access_count", st.getAccessCount());
        m.put("last_accessed_at", st.getLastAccessedAt() == null ? null : st.getLastAccessedAt().toString());
        return m;
    }

    // ------------------------------------------------------------------
    // 令牌生成与哈希
    // ------------------------------------------------------------------

    private String generateToken() {
        byte[] buf = new byte[TOKEN_BYTES];
        random.nextBytes(buf);
        return Base64.getUrlEncoder().withoutPadding().encodeToString(buf);
    }

    static String sha256Hex(String s) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] d = md.digest(s.getBytes(StandardCharsets.UTF_8));
            StringBuilder sb = new StringBuilder(d.length * 2);
            for (byte b : d) sb.append(String.format("%02x", b));
            return sb.toString();
        } catch (Exception e) {
            throw new IllegalStateException("SHA-256 不可用", e);
        }
    }

    private static String nullToEmpty(String s) { return s == null ? "" : s; }

    private static String truncate(String s, int max) {
        return s.length() <= max ? s : s.substring(0, max);
    }
}
