package com.health.controller;

import com.health.entity.OperationLog;
import com.health.entity.PasswordAuditLog;
import com.health.entity.User;
import com.health.repository.OperationLogRepository;
import com.health.repository.PasswordAuditLogRepository;
import com.health.util.BusinessException;
import com.health.util.ErrorCode;
import org.springframework.http.HttpStatus;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.*;

import java.util.List;
import java.util.Objects;

/**
 * 操作结果查证（T2 / 契约 C03）。
 *
 * 场景：用户提交了一个写操作，还没返回就切了账号。前端把它标成"结果待确认"。
 * 用户回到原账号后，按 operationId 来问："那次保存到底成功没有？"
 *
 * 授权
 * ----
 * **只能查自己发起的操作**。查别人的 operationId 一律 403 ——
 * 即使 operationId 是 UUID 猜不到，也不能依赖"猜不到"当权限。
 */
@RestController
@RequestMapping("/api/operations")
public class OperationLogController {

    private final OperationLogRepository repository;
    private final PasswordAuditLogRepository passwordAuditLogRepository;

    public OperationLogController(OperationLogRepository repository,
                                  PasswordAuditLogRepository passwordAuditLogRepository) {
        this.repository = repository;
        this.passwordAuditLogRepository = passwordAuditLogRepository;
    }

    /**
     * 口令变更审计查询（WP-08）。仅管理员可访问。
     *
     * 与 get(operationId) 的"只能查自己"不同：口令审计是安全事件，
     * 必须由管理员跨账号查看，否则无法发现"某账号在异常 IP 被改密"。
     */
    @GetMapping("/password-audit")
    @PreAuthorize("hasRole('ADMIN')")
    public List<PasswordAuditLog> passwordAudit(@RequestParam(required = false) String targetUsername,
                                                Authentication authentication) {
        requireAdmin(authentication);
        if (targetUsername != null && !targetUsername.trim().isEmpty()) {
            return passwordAuditLogRepository.findTop50ByTargetUsernameOrderByCreatedAtDesc(targetUsername.trim());
        }
        return passwordAuditLogRepository.findTop50ByOrderByCreatedAtDesc();
    }

    private static void requireAdmin(Authentication auth) {
        if (auth == null || auth.getAuthorities() == null
                || auth.getAuthorities().stream().noneMatch(a -> "ROLE_ADMIN".equals(a.getAuthority()))) {
            throw new BusinessException(HttpStatus.FORBIDDEN, ErrorCode.FORBIDDEN, "仅管理员可查看口令审计");
        }
    }

    @GetMapping("/{operationId}")
    public OperationLog get(@PathVariable String operationId, Authentication authentication) {
        OperationLog entry = repository.findByOperationId(operationId)
                .orElseThrow(() -> new BusinessException(HttpStatus.NOT_FOUND, ErrorCode.NOT_FOUND,
                        "操作记录不存在（可能是请求还没到服务端）"));

        Integer uid = currentUserId(authentication);
        if (uid == null) {
            throw new BusinessException(HttpStatus.UNAUTHORIZED, ErrorCode.UNAUTHORIZED, "缺少身份");
        }
        if (!Objects.equals(entry.getActorId(), uid)) {
            // 不区分"不存在"和"无权限"之外的信息，避免泄露他人操作是否存在
            throw new BusinessException(HttpStatus.FORBIDDEN, ErrorCode.FORBIDDEN,
                    "无权查看该操作记录");
        }
        return entry;
    }

    private static Integer currentUserId(Authentication auth) {
        if (auth == null) return null;
        Object principal = auth.getPrincipal();
        if (principal instanceof User) return ((User) principal).getUserId();
        return null;
    }
}
