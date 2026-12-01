package com.health.util;

import com.health.dto.ApiResponse;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DataAccessException;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;

import javax.persistence.PersistenceException;
import java.sql.SQLException;

/**
 * Controller {@code catch} 分支的统一错误出口。
 *
 * <p><b>2026-10-18 实测缺陷</b>：全项目 13 处写法都是
 * <pre>
 *   catch (Exception e) {
 *       return ResponseEntity.badRequest().body(ApiResponse.error(e.getMessage()));
 *   }
 * </pre>
 * 把异常原文直接返给客户端。实测触发：注册时数据库写入失败，前端收到
 * {@code "could not execute statement; nested exception is
 * org.hibernate.exception.GenericJDBCException: could not execute statement"}
 * —— 暴露了 ORM 框架、异常类型与执行路径；同时 HTTP 是 400 而 body code 是 500
 * （{@link ApiResponse#error(String)} 单参重载固定写 500），语义自相矛盾。</p>
 *
 * <p>口径：</p>
 * <ul>
 *   <li><b>业务异常</b>（"用户名已被占用""食物不存在"）：400 + 原文案，用户需要看到原因；</li>
 *   <li><b>基础设施异常</b>（ORM/JDBC/连接池）：500 + 固定文案，原文只进日志。</li>
 * </ul>
 *
 * <p>注意：这里判断的是<b>整条 cause 链</b>。Spring 有时会把 Hibernate 异常包成
 * {@code JpaSystemException}，有时原样抛出（取决于是否在事务代理内），只判断最外层会漏。</p>
 */
public final class ErrorResponses {

    private static final Logger log = LoggerFactory.getLogger(ErrorResponses.class);

    /** 固定对外文案：不透露任何技术栈 / SQL / 表名 */
    private static final String GENERIC_500 = "服务暂时不可用，请稍后重试";

    private ErrorResponses() {
    }

    /**
     * 把一个被 Controller 捕获的异常转成统一响应。
     *
     * @param action 业务动作名（仅用于日志，如 "注册" / "保存饮食记录"）
     * @param e      捕获到的异常
     */
    public static <T> ResponseEntity<ApiResponse<T>> of(String action, Exception e) {
        if (isInfrastructure(e)) {
            log.error("{}失败（基础设施异常，已隐藏细节）", action, e);
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(), GENERIC_500));
        }
        String message = (e.getMessage() == null || e.getMessage().trim().isEmpty())
                ? "请求处理失败，请稍后重试"
                : e.getMessage();
        log.warn("{}失败（业务异常）: {}", action, message);
        return ResponseEntity.badRequest()
                .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), message));
    }

    /**
     * 判断异常链上是否存在基础设施异常（数据库 / ORM / SQL）。
     *
     * <p>防御性遍历：cause 链理论上可能成环（自定义异常实现不当），
     * 故限制最大深度，避免这里自己变成死循环。</p>
     */
    public static boolean isInfrastructure(Throwable e) {
        Throwable current = e;
        for (int depth = 0; current != null && depth < 12; depth++) {
            if (current instanceof DataAccessException
                    || current instanceof PersistenceException
                    || current instanceof SQLException
                    || isHibernateException(current)) {
                return true;
            }
            Throwable cause = current.getCause();
            if (cause == current) {
                break;
            }
            current = cause;
        }
        return false;
    }

    /**
     * 按类名判断 Hibernate 异常，避免在编译期硬依赖 hibernate-core。
     *
     * <p>项目是 JPA + Hibernate 实现，但显式 import {@code org.hibernate.HibernateException}
     * 会让「换 JPA 实现」变成编译失败；这里按类名 + 包名判断，等价且更松耦合。</p>
     */
    private static boolean isHibernateException(Throwable t) {
        for (Class<?> c = t.getClass(); c != null; c = c.getSuperclass()) {
            Package pkg = c.getPackage();
            if (pkg != null && pkg.getName().startsWith("org.hibernate")
                    && c.getSimpleName().endsWith("Exception")) {
                return true;
            }
        }
        return false;
    }
}
