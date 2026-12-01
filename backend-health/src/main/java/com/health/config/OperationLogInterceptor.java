package com.health.config;

import com.health.entity.OperationLog;
import com.health.entity.User;
import com.health.repository.OperationLogRepository;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.stereotype.Component;
import org.springframework.web.servlet.HandlerInterceptor;

import javax.servlet.http.HttpServletRequest;
import javax.servlet.http.HttpServletResponse;

/**
 * 写操作留痕（T2 / 契约 C03）。
 *
 * 为什么是 Interceptor 而不是 Filter
 * ----------------------------------
 * 需要在 Security 之后执行，才能从 {@code SecurityContextHolder} 拿到
 * 已认证的 actorId。Filter 阶段认证可能还没完成。
 *
 * 为什么只记写方法
 * ----------------
 * 读请求没有"结果待确认"的问题 —— 没查到就是没查到，重发一次即可。
 * 全量记录会让表迅速膨胀，且读请求含的私人查询条件不该留痕。
 *
 * 失败不影响主流程
 * ----------------
 * 留痕是辅助能力。如果记录失败就阻断用户的操作，那是本末倒置 ——
 * 所以所有异常都在这里吞掉，只打 warn 日志。
 */
@Component
public class OperationLogInterceptor implements HandlerInterceptor {

    private static final Logger log = LoggerFactory.getLogger(OperationLogInterceptor.class);

    /** 客户端在请求头里带的操作标识 */
    public static final String HEADER = "X-Operation-Id";

    private static final String ATTR = "__operationLog";

    private final OperationLogRepository repository;

    public OperationLogInterceptor(OperationLogRepository repository) {
        this.repository = repository;
    }

    @Override
    public boolean preHandle(HttpServletRequest request, HttpServletResponse response, Object handler) {
        try {
            if (!isWrite(request.getMethod())) return true;
            String operationId = request.getHeader(HEADER);
            if (operationId == null || operationId.trim().isEmpty()) return true;

            OperationLog entry = new OperationLog();
            entry.setOperationId(operationId.trim());
            entry.setActorId(currentUserId());
            entry.setSubjectId(resolveSubjectId(request));
            entry.setMethod(request.getMethod());
            entry.setPath(request.getRequestURI());
            entry.setCreatedAt(System.currentTimeMillis());
            repository.save(entry);
            request.setAttribute(ATTR, entry);
        } catch (Exception e) {
            // 留痕失败不能挡住业务
            log.warn("操作留痕失败: {}", e.getMessage());
        }
        return true;
    }

    @Override
    public void afterCompletion(HttpServletRequest request, HttpServletResponse response,
                                Object handler, Exception ex) {
        try {
            Object attr = request.getAttribute(ATTR);
            if (!(attr instanceof OperationLog)) return;
            OperationLog entry = (OperationLog) attr;
            int status = response.getStatus();
            entry.setStatusCode(status);
            entry.setSuccess(status >= 200 && status < 300);
            entry.setFinishedAt(System.currentTimeMillis());
            repository.save(entry);
        } catch (Exception e) {
            log.warn("操作结果落库失败: {}", e.getMessage());
        }
    }

    private static boolean isWrite(String method) {
        if (method == null) return false;
        String m = method.toUpperCase();
        return "POST".equals(m) || "PUT".equals(m) || "PATCH".equals(m) || "DELETE".equals(m);
    }

    /** 数据归属人：代管时前端会带 targetUserId，否则等于操作人自己 */
    private static Integer resolveSubjectId(HttpServletRequest request) {
        String raw = request.getParameter("targetUserId");
        if (raw != null) {
            try {
                return Integer.valueOf(raw.trim());
            } catch (NumberFormatException ignored) {
                // 非法值按"操作自己"处理，不阻断
            }
        }
        return currentUserId();
    }

    private static Integer currentUserId() {
        Authentication auth = SecurityContextHolder.getContext().getAuthentication();
        if (auth == null) return null;
        Object principal = auth.getPrincipal();
        if (principal instanceof User) return ((User) principal).getUserId();
        return null;
    }
}
