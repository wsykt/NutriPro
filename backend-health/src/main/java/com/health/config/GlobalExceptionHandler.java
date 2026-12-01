package com.health.config;

import com.health.dto.ApiResponse;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DataAccessException;
import org.springframework.dao.OptimisticLockingFailureException;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.web.bind.MethodArgumentNotValidException;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.access.AccessDeniedException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;

/**
 * 全局异常处理器：
 * 任何未被 Controller 显式捕获的异常都将在这里被兜底处理，
 * 避免用户看到 Tomcat 默认的 500 空白页或堆栈信息。
 *
 * 2026-10-16 修正两处语义错误：
 * - NPE 不再映射成 401（此前把真实空指针 bug 伪装成"未登录"，掩盖缺陷）；
 * - 兜底分支补日志（此前吞异常不打日志，线上排障无迹可寻）。
 *
 * 2026-10-18 补两类被"RuntimeException 兜底"吞掉语义的异常：
 * - {@link AccessDeniedException}（{@code @PreAuthorize} 拒绝时抛出）继承自
 *   RuntimeException，会被下面的 handleRuntime 捕成 **HTTP 400**，
 *   导致所有"非管理员访问管理端点"返回 400（前端按 403 才触发的提示不生效）。
 *   必须单独处理成 403。
 * - {@link DataAccessException}（JPA/SQL 异常）也继承 RuntimeException，原实现会把
 *   `e.getMessage()` 原样返给客户端，其中常含表名/列名/SQL 片段（信息泄漏）。
 *   改为固定文案 + 500。
 */
@RestControllerAdvice
public class GlobalExceptionHandler {

    private static final Logger log = LoggerFactory.getLogger(GlobalExceptionHandler.class);

    @ExceptionHandler(ResponseStatusException.class)
    public ResponseEntity<ApiResponse<Object>> handleStatus(ResponseStatusException e) {
        return ResponseEntity.status(e.getStatus()).body(ApiResponse.error(e.getStatus().value(),
                e.getReason() == null ? "请求无法完成" : e.getReason()));
    }

    @ExceptionHandler(OptimisticLockingFailureException.class)
    public ResponseEntity<ApiResponse<Object>> handleOptimisticConflict(OptimisticLockingFailureException e) {
        // 候选上有 @Version：两个请求同时改同一条时，后提交的会走到这里。
        // 必须带 errorCode，前端才能区分"别人先改了"和"服务坏了"。
        log.warn("乐观锁冲突（并发修改同一记录）: {}", e.getMessage());
        return ResponseEntity.status(HttpStatus.CONFLICT)
                .body(ApiResponse.error(409, com.health.util.ErrorCode.CANDIDATE_CHANGED,
                        "记录已被修改，请刷新后重试"));
    }

    @ExceptionHandler(MethodArgumentNotValidException.class)
    public ResponseEntity<ApiResponse<Object>> handleValidation(MethodArgumentNotValidException e) {
        return ResponseEntity.badRequest().body(ApiResponse.error(400, "请求参数缺失或格式错误"));
    }

    /**
     * 方法级安全（{@code @PreAuthorize}）拒绝 → 403。
     *
     * <p>注意顺序无关：Spring 按"最具体异常类型"选择 handler，
     * {@code AccessDeniedException} 比 {@code RuntimeException} 更具体，必然命中这里。</p>
     */
    /**
     * 业务异常：带机器可读的 errorCode。
     *
     * 必须放在通用 RuntimeException 处理器之前按类型匹配 —— Spring 会选最具体的那个。
     */
    @ExceptionHandler(com.health.util.BusinessException.class)
    public ResponseEntity<ApiResponse<Object>> handleBusiness(com.health.util.BusinessException e) {
        String reason = e.getReason() != null ? e.getReason() : "请求无法完成";
        log.warn("业务异常 [{}]: {}", e.getErrorCode(), reason);
        // 任务 ID 单独给字段：前端靠它重试，不靠解析文案
        return ResponseEntity.status(e.getStatus())
                .body(ApiResponse.error(e.getStatus().value(), e.getErrorCode(), reason,
                        e.getGenerationId()));
    }

    @ExceptionHandler(AccessDeniedException.class)
    public ResponseEntity<ApiResponse<Object>> handleAccessDenied(AccessDeniedException e) {
        // 只记 warn 不记栈：拒绝是预期路径（普通用户点了管理入口），不是系统故障
        log.warn("拒绝访问: {}", e.getMessage());
        return ResponseEntity.status(HttpStatus.FORBIDDEN)
                .body(ApiResponse.error(HttpStatus.FORBIDDEN.value(), "无权访问该资源"));
    }

    /**
     * 统一授权拒绝 → 401 / 403 / 503 + 可区分的 errorCode（docs/203）。
     *
     * <p>未登录、无关、关系未生效、关系已失效、动作越界、授权查询不可用，
     * 六种情况不能压成同一个错误：前端据此决定"去登录 / 去找家属确认 / 重新邀请 /
     * 稍后重试"，运维据此区分业务拒绝与基础设施故障。</p>
     */
    @ExceptionHandler(com.health.security.SubjectAccessDeniedException.class)
    public ResponseEntity<ApiResponse<Object>> handleSubjectAccessDenied(
            com.health.security.SubjectAccessDeniedException e) {
        if (e.getReason() == com.health.security.AccessDenialReason.LOOKUP_UNAVAILABLE) {
            log.error("授权校验不可用（fail-closed）: {}", e.getMessage());
        } else {
            log.warn("授权拒绝 [{}]: {}", com.health.security.AccessDenialHttp.errorCode(e.getReason()),
                    e.getMessage());
        }
        return com.health.security.AccessDenialHttp.toResponse(e);
    }

    /**
     * 上游 AI 服务不可用 → 503。
     *
     * <p>必须和"业务拒绝"分开：403/400 是"你不该这么做"，
     * 503 是"现在做不了，稍后重试"。混成一种，前端就只能猜。</p>
     */
    @ExceptionHandler(com.health.service.AiServiceUnavailableException.class)
    public ResponseEntity<ApiResponse<Object>> handleAiUnavailable(com.health.service.AiServiceUnavailableException e) {
        log.warn("AI 服务不可用: {}", e.getMessage());
        String message = e.getMessage() == null || e.getMessage().isEmpty()
                ? "AI 服务暂时不可用，请稍后重试" : e.getMessage();
        return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
                .body(ApiResponse.error(HttpStatus.SERVICE_UNAVAILABLE.value(),
                        com.health.util.ErrorCode.AI_SERVICE_UNAVAILABLE, message));
    }

    /** 数据库访问异常 → 500 固定文案（异常消息可能含 SQL/表结构，不得外泄） */
    @ExceptionHandler(DataAccessException.class)
    public ResponseEntity<ApiResponse<Object>> handleDataAccess(DataAccessException e) {
        // 并发写冲突不是"服务坏了"，是"现在忙，等一下再来"。
        // 端到端并发验证时发现：两个发布请求同时到，SQLite 的写锁让第二个抛
        // SQLITE_BUSY，被这里统一包成 500 —— 前端会以为是服务故障去报障，
        // 而不是"保持同一幂等键重试"。方案要求这种情况是 503 / RETRY_LATER。
        if (isLockBusy(e)) {
            log.warn("数据库繁忙（并发写冲突）: {}", e.getMessage());
            return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
                    .body(ApiResponse.error(HttpStatus.SERVICE_UNAVAILABLE.value(),
                            com.health.util.ErrorCode.RETRY_LATER,
                            "系统繁忙，请稍后重试；重试时请保持同一幂等键"));
        }
        log.error("数据库访问异常", e);
        return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(),
                        "数据访问失败，请稍后重试"));
    }

    /**
     * 是否是"锁冲突/忙"这一类可重试的数据库错误。
     *
     * 逐层看 cause：SQLite 驱动抛的 SQLITE_BUSY 会被 Hibernate 和 Spring 包好几层，
     * 只判最外层类型会漏。
     */
    private static boolean isLockBusy(Throwable e) {
        for (Throwable t = e; t != null; t = t.getCause()) {
            if (t instanceof org.springframework.dao.CannotAcquireLockException
                    || t instanceof org.springframework.dao.PessimisticLockingFailureException
                    || t instanceof org.springframework.dao.QueryTimeoutException) {
                return true;
            }
            String msg = t.getMessage();
            if (msg != null) {
                String m = msg.toLowerCase();
                if (m.contains("sqlite_busy") || m.contains("database is locked")
                        || m.contains("database table is locked")) {
                    return true;
                }
            }
            if (t.getCause() == t) break;
        }
        return false;
    }

    @ExceptionHandler(RuntimeException.class)
    public ResponseEntity<ApiResponse<Object>> handleRuntime(RuntimeException e) {
        log.warn("业务运行时异常: {}", e.getMessage(), e);
        String message = (e.getMessage() != null && !e.getMessage().isEmpty())
                ? e.getMessage()
                : "服务器处理请求失败，请稍后重试";
        return ResponseEntity.status(HttpStatus.BAD_REQUEST).body(ApiResponse.error(message));
    }

    @ExceptionHandler(IllegalArgumentException.class)
    public ResponseEntity<ApiResponse<Object>> handleIllegalArg(IllegalArgumentException e) {
        log.warn("非法参数: {}", e.getMessage(), e);
        return ResponseEntity.status(HttpStatus.BAD_REQUEST)
                .body(ApiResponse.error(e.getMessage() != null ? e.getMessage() : "请求参数错误"));
    }

    @ExceptionHandler(NullPointerException.class)
    public ResponseEntity<ApiResponse<Object>> handleNPE(NullPointerException e) {
        // 真实空指针是程序缺陷，不应伪装成"未登录"；记 500 并留日志。
        log.error("未预期的空指针异常", e);
        return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                .body(ApiResponse.error("服务器处理请求失败，请稍后重试"));
    }

    @ExceptionHandler(Exception.class)
    public ResponseEntity<ApiResponse<Object>> handleAll(Exception e) {
        log.error("未处理异常", e);
        return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                .body(ApiResponse.error("服务器处理请求失败，请稍后重试"));
    }
}
