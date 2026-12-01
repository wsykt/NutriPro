package com.health.util;

import com.health.dto.ApiResponse;
import com.health.entity.User;
import com.health.security.AccessAction;
import com.health.security.AccessDenialHttp;
import com.health.security.SubjectAccessDecision;
import com.health.security.SubjectAccessDeniedException;
import com.health.security.SubjectAccessPolicy;
import com.health.service.FamilyRelationService;
import com.health.service.ProfileService;
import lombok.extern.slf4j.Slf4j;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;

/**
 * 鉴权与代录授权的**唯一事实源**。
 *
 * 覆盖两件事
 * ---------
 * 1. **我是谁**：{@link #currentUser(Authentication, ProfileService)}；
 * 2. **我能以谁的身份操作**：{@link #resolveOperateUserId(Integer, Integer, FamilyRelationService)}
 *    （亲属代录的监护关系校验）。
 *
 * 为什么抽出来
 * ------------
 * 改造前，8 个 Controller 各自定义了一份私有的 ``extractUser(Authentication)``，
 * 而且**语义不一致**，分成两派：
 *
 * - A 派（AiConsultController / ExerciseRecordController）：
 *   principal 不是 ``User`` 时，回退 ``profileService.findByUsername(...)`` 查库；
 * - B 派（ProfileController / DietController / FileController /
 *   NutritionReportController / BodyMetricsHistoryController / FamilyRelationController）：
 *   principal 不是 ``User`` 就直接返回 ``null`` → 上游报 401。
 *
 * 这意味着**同一个 token、同一个用户**，打到不同接口可能一边正常一边 401。
 * 这类"看运气"的鉴权最难排查，因为出错的一方看起来"逻辑也很合理"。
 *
 * 统一口径（两个重载）
 * --------------------
 * 1. 无认证信息 → null；
 * 2. principal 已是 ``User`` → 直接用；
 * 3. 否则按 ``authentication.getName()`` 回查库；查不到或异常 → null。
 *
 * **关于第 3 步的行为保留**：改造前 8 个 Controller 分成两派（见上文），
 * 本轮是**行为保持的重构**——已注入 ``ProfileService`` 的 3 个走双参重载
 * （保留 A 派回查兜底），未注入的 5 个走单参重载（保留 B 派直接 null）。
 * 没有为了"统一"而给 5 个 Controller 新加依赖：那会改构造函数签名、
 * 动到与本次无关的测试，而当前 JwtFilter 塞进 principal 的就是 ``User``，
 * 第 3 步实际不会执行。真正的口径统一（让 5 个也具备回查能力）列为后续项。
 *
 * 注意第 3 步会打数据库，但只在 principal 非 User 时发生。
 */
@Slf4j
public final class AuthUtil {

    private AuthUtil() {
    }

    /**
     * 只认 principal 已是 ``User`` 的情形；否则返回 null。
     *
     * 供原本就没有注入 ``ProfileService`` 的 Controller 使用 —— 保持它们
     * 的既有行为不变（改造前这些 Controller 就是这么写的）。
     */
    public static User currentUser(Authentication authentication) {
        return currentUser(authentication, null);
    }

    /**
     * 取当前用户名（用于记录审核人 / 发布人 / 回滚操作人）。
     *
     * 为什么不能用 {@code authentication.getName()}
     * --------------------------------------------
     * {@code JwtFilter} 放进 Authentication 的 principal 是 **User 实体**，
     * 而 {@code AbstractAuthenticationToken.getName()} 的实现是
     * {@code getPrincipal().toString()} —— 实体没重写 toString，于是拿到的是
     * {@code com.health.entity.User@59b79836}。
     *
     * 结果是发布记录里的"操作人"字段完全不可用：事后审计看到一串哈希，
     * 根本不知道是谁发的。单元测试直接传 {@code "dietitian-a"} 字符串，
     * 把这个问题完全掩盖了 —— 只有真跑一遍 HTTP 才暴露。
     */
    public static String username(Authentication authentication) {
        if (authentication == null) return null;
        Object principal = authentication.getPrincipal();
        if (principal instanceof User) {
            String name = ((User) principal).getUsername();
            if (name != null && !name.trim().isEmpty()) return name;
        }
        String name = authentication.getName();
        if (name == null) return null;
        // 兜底：万一是实体 toString，宁可为空也不要存一串对象哈希进审计字段
        if (name.contains("@") && name.startsWith("com.health.")) return null;
        return name.trim().isEmpty() ? null : name;
    }

    /**
     * 从 Spring Security 的 Authentication 解析出当前用户；解析不出返回 null。
     *
     * @param authentication Spring 注入的认证信息，可能为 null
     * @param profileService 用户查询服务，仅在 principal 非 User 时使用；可为 null
     */
    public static User currentUser(Authentication authentication, ProfileService profileService) {
        if (authentication == null) {
            return null;
        }
        Object principal = authentication.getPrincipal();
        if (principal instanceof User) {
            return (User) principal;
        }
        if (profileService == null || principal == null) {
            return null;
        }
        try {
            return profileService.findByUsername(authentication.getName());
        } catch (Exception e) {
            return null;
        }
    }

    /**
     * 代录场景下解析"本次操作落在哪个 userId 上"；无权代录返回 {@code -1}。
     *
     * @deprecated 2026-11-14 起统一走 {@link #decide} / {@link #requireOperateUserId}：
     *             本方法只能表达"允许/拒绝"，丢掉了拒绝原因（未登录 / 无关 / 关系已失效），
     *             新代码不要再用它。保留是为了兼容既有调用点与测试。
     */
    @Deprecated
    public static int resolveOperateUserId(Integer currentUserId, Integer targetUserId,
                                           FamilyRelationService relationService) {
        SubjectAccessDecision decision = decide(currentUserId, targetUserId, AccessAction.WRITE, relationService);
        return decision.isAllowed() ? decision.getSubjectId() : -1;
    }

    /**
     * 统一授权判定：actor 能否对 subject 执行 action。
     *
     * <p>四种情形（本人 / 已确认代管 / 关系未生效或已撤销 / 越权）与逐动作
     * 矩阵都在 {@link SubjectAccessPolicy} 内，这里只做参数透传，保证
     * Controller、Service、长任务复查用的是同一份判断。</p>
     */
    public static SubjectAccessDecision decide(Integer actorId, Integer subjectId, AccessAction action,
                                               FamilyRelationService relationService) {
        return SubjectAccessPolicy.decide(actorId, subjectId, action, relationService);
    }

    /**
     * 判定并返回可操作的数据归属人；拒绝时抛出带原因的
     * {@link SubjectAccessDeniedException}（全局异常处理器映射 401/403/503）。
     */
    public static int requireOperateUserId(Integer actorId, Integer subjectId, AccessAction action,
                                           FamilyRelationService relationService) {
        SubjectAccessDecision decision = decide(actorId, subjectId, action, relationService);
        if (!decision.isAllowed()) {
            throw new SubjectAccessDeniedException(decision);
        }
        return decision.getSubjectId();
    }

    /**
     * 就地构造拒绝响应（用于不能抛异常或已持有 ResponseEntity 的接口）。
     * 状态码/错误码映射与全局异常处理器共用 {@code AccessDenialHttp}。
     */
    public static <T> ResponseEntity<ApiResponse<T>> denied(SubjectAccessDecision decision) {
        return AccessDenialHttp.toResponse(new SubjectAccessDeniedException(decision));
    }

    /**
     * 统一的"未登录"响应：HTTP 401 + body code 401。
     *
     * 为什么抽出来
     * ------------
     * 改造前 3 个 Controller 各写一份，而且**body 里的 code 不一致**：
     * DietController 用 {@code ApiResponse.error(401, msg)}（code=401），
     * 另两个用 {@code ApiResponse.error(msg)} —— 那个重载把 code 硬编码成
     * **500**。结果是同一个"请先登录"，HTTP 状态都是 401，body 里却一半写
     * 401 一半写 500。当前前端跳登录只看 HTTP 状态所以没暴露，但任何按
     * body.code 判断的消费方都会把它当成服务器错误。
     *
     * @param <T> 由调用方的返回类型推断；因类型变量未绑定，这里必须做一次
     *             unchecked 转型（与 DietController 原实现相同）
     */
    @SuppressWarnings("unchecked")
    public static <T> ResponseEntity<ApiResponse<T>> unauthorized() {
        return (ResponseEntity<ApiResponse<T>>) (ResponseEntity)
                ResponseEntity.status(HttpStatus.UNAUTHORIZED)
                        .body(ApiResponse.error(HttpStatus.UNAUTHORIZED.value(), "请先登录"));
    }

    /**
     * 统一的"无权操作"响应：HTTP 403 + body code 403。
     *
     * 与 {@link #unauthorized()} 同一个坑：DietController 原本写对了
     * （{@code error(403, msg)}），NutritionReportController 用
     * {@code error(msg)} —— body code 变成 **500**。已统一。
     */
    @SuppressWarnings("unchecked")
    public static <T> ResponseEntity<ApiResponse<T>> forbidden(String msg) {
        return (ResponseEntity<ApiResponse<T>>) (ResponseEntity)
                ResponseEntity.status(HttpStatus.FORBIDDEN)
                        .body(ApiResponse.error(HttpStatus.FORBIDDEN.value(), msg));
    }

    /**
     * 读权限判定：当前用户能否查看 {@code targetUserId} 的数据。
     *
     * 为什么单独一个方法（而不是让调用方自己拼条件）
     * ----------------------------------------------
     * {@code BodyMetricsHistoryController} 的读路径原本内联：
     * {@code user.getUserId().equals(target) && relationService.isConfirmedGuardian(...)}，
     * 与 {@link #resolveOperateUserId} 的写路径**同源不同实现**，两个后果：
     *
     * 1. **fail-open**：内联版不 catch 异常——监护关系查询一旦抛异常
     *    （库抖动），请求直接 500；而写路径早已降级为"拒绝 + warn 留痕"。
     *    同一个用户的读、写两条路径，抗故障行为不一样。
     * 2. {@code relationService} 未判 null，null 时 NPE。
     *
     * 口径与写路径完全一致（本人 / 已确认监护人 / 其余 fail-closed 拒绝），
     * 异常与 null 一律按拒绝处理并留痕。
     *
     * @param currentUserId   当前登录用户 id
     * @param targetUserId    被查看的用户 id
     * @param relationService 监护关系查询服务，可为 null（null 时只允许看本人）
     */
    public static boolean canViewUserData(Integer currentUserId, Integer targetUserId,
                                          FamilyRelationService relationService) {
        if (currentUserId == null || targetUserId == null) {
            return false;
        }
        return decide(currentUserId, targetUserId, AccessAction.READ, relationService).isAllowed();
    }
}