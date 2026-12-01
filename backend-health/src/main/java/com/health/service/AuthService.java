package com.health.service;

import com.health.dto.LoginRequest;
import com.health.dto.RegisterRequest;
import com.health.dto.ResetPasswordRequest;
import com.health.entity.PasswordAuditLog;
import com.health.entity.User;
import com.health.repository.PasswordAuditLogRepository;
import com.health.repository.UserRepository;
import com.health.security.JwtUtil;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.stereotype.Service;
import org.springframework.web.context.request.RequestAttributes;
import org.springframework.web.context.request.RequestContextHolder;
import org.springframework.web.context.request.ServletRequestAttributes;

import lombok.extern.slf4j.Slf4j;

import javax.servlet.http.HttpServletRequest;
import java.util.HashMap;
import java.util.Map;

@Slf4j
@Service
public class AuthService {

    private final UserRepository userRepository;
    private final PasswordEncoder passwordEncoder;
    private final JwtUtil jwtUtil;
    private final PasswordAuditLogRepository passwordAuditLogRepository;

    public AuthService(UserRepository userRepository, PasswordEncoder passwordEncoder, JwtUtil jwtUtil,
                       PasswordAuditLogRepository passwordAuditLogRepository) {
        this.userRepository = userRepository;
        this.passwordEncoder = passwordEncoder;
        this.jwtUtil = jwtUtil;
        this.passwordAuditLogRepository = passwordAuditLogRepository;
    }

    public Map<String, Object> register(RegisterRequest req) {
        log.info("开始用户注册, username={}", req.getUsername());
        if (req.getUsername() == null || req.getUsername().trim().isEmpty()) {
            throw new RuntimeException("用户名不能为空");
        }
        if (req.getPassword() == null || req.getPassword().length() < 6) {
            throw new RuntimeException("密码长度至少 6 位");
        }
        if (userRepository.existsByUsername(req.getUsername())) {
            throw new RuntimeException("用户名已被占用");
        }

        User user = new User(req.getUsername(), passwordEncoder.encode(req.getPassword()));
        if (req.getGender() != null) user.setGender(req.getGender());
        if (req.getHeight() != null) user.setHeight(req.getHeight());
        if (req.getWeight() != null) user.setWeight(req.getWeight());
        if (req.getAge() != null) user.setAge(req.getAge());
        // 白名单校验：非法值必须在入库前拦下（否则 DB CHECK 抛 GenericJDBCException，
        // 用户只看到"服务暂时不可用"，且原文案会泄漏 ORM 细节）
        String crowdType = com.health.util.CrowdTypes.normalize(req.getCrowdType());
        if (crowdType != null) user.setCrowdType(crowdType);

        userRepository.save(user);

        String token = jwtUtil.generateToken(user.getUserId(), user.getUsername(), user.getRole());
        Map<String, Object> result = new HashMap<>();
        result.put("access_token", token);
        result.put("token_type", "bearer");
        result.put("user_id", user.getUserId());
        result.put("username", user.getUsername());
        result.put("crowd_type", user.getCrowdType());
        result.put("role", user.getRole());
        return result;
    }

    public Map<String, Object> login(LoginRequest req) {
        if (req.getUsername() == null || req.getUsername().trim().isEmpty()) {
            throw new RuntimeException("用户名不能为空");
        }
        User user = userRepository.findByUsername(req.getUsername())
                .orElseThrow(() -> new RuntimeException("用户名或密码错误"));
        if (!passwordEncoder.matches(req.getPassword(), user.getPassword())) {
            throw new RuntimeException("用户名或密码错误");
        }

        String token = jwtUtil.generateToken(user.getUserId(), user.getUsername(), user.getRole());
        Map<String, Object> result = new HashMap<>();
        result.put("access_token", token);
        result.put("token_type", "bearer");
        result.put("user_id", user.getUserId());
        result.put("username", user.getUsername());
        result.put("crowd_type", user.getCrowdType());
        result.put("role", user.getRole());
        log.info("用户登录成功, userId={}", user.getUserId());
        return result;
    }

    public Map<String, Object> resetPassword(ResetPasswordRequest req) {
        String targetUsername = req.getUsername() == null ? null : req.getUsername().trim();
        User target = null;
        try {
            if (targetUsername == null || targetUsername.isEmpty()) {
                throw new RuntimeException("用户名不能为空");
            }
            if (req.getNewPassword() == null || req.getNewPassword().length() < 6) {
                throw new RuntimeException("新密码长度至少 6 位");
            }

            target = userRepository.findByUsername(targetUsername)
                    .orElseThrow(() -> new RuntimeException("该用户不存在"));

            // 安全加固：必须携带旧密码且校验通过（BCrypt matches），防止仅凭用户名即可接管账号
            if (req.getOldPassword() == null || req.getOldPassword().isEmpty()
                    || !passwordEncoder.matches(req.getOldPassword(), target.getPassword())) {
                throw new RuntimeException("旧密码不正确");
            }

            target.setPassword(passwordEncoder.encode(req.getNewPassword()));
            userRepository.save(target);

            Map<String, Object> result = new HashMap<>();
            result.put("user_id", target.getUserId());
            result.put("username", target.getUsername());
            result.put("message", "密码重置成功");

            recordAudit(target.getUserId(), target.getUsername(), true, "SUCCESS");
            return result;
        } catch (RuntimeException e) {
            recordAudit(target == null ? null : target.getUserId(), targetUsername, false, reasonCodeOf(e));
            throw e;
        }
    }

    /**
     * 口令审计：只记录结果码，不记录旧口令/新口令/哈希。
     * 审计写入失败不能影响改密本身，因此单独兜底。
     */
    private void recordAudit(Integer targetUserId, String targetUsername, boolean success, String reasonCode) {
        try {
            Authentication auth = SecurityContextHolder.getContext().getAuthentication();
            PasswordAuditLog entry = new PasswordAuditLog();
            if (auth != null && auth.getPrincipal() instanceof User) {
                User actor = (User) auth.getPrincipal();
                entry.setActorId(actor.getUserId());
                entry.setActorUsername(actor.getUsername());
            }
            entry.setTargetUserId(targetUserId);
            entry.setTargetUsername(targetUsername);
            entry.setSuccess(success);
            entry.setReasonCode(reasonCode);
            entry.setClientIp(currentClientIp());
            entry.setCreatedAt(System.currentTimeMillis());
            passwordAuditLogRepository.save(entry);
        } catch (Exception e) {
            log.warn("口令审计写入失败（不影响改密主流程）: {}", e.getMessage());
        }
    }

    /** 把内部错误信息收敛成固定结果码，避免把可变文案写进审计。 */
    private static String reasonCodeOf(RuntimeException e) {
        String message = e.getMessage();
        if ("用户名不能为空".equals(message)) return "EMPTY_USERNAME";
        if ("新密码长度至少 6 位".equals(message)) return "INVALID_NEW_PASSWORD";
        if ("该用户不存在".equals(message)) return "USER_NOT_FOUND";
        if ("旧密码不正确".equals(message)) return "OLD_PASSWORD_MISMATCH";
        return "INTERNAL_ERROR";
    }

    private static String currentClientIp() {
        RequestAttributes attributes = RequestContextHolder.getRequestAttributes();
        if (!(attributes instanceof ServletRequestAttributes)) {
            return null;
        }
        HttpServletRequest request = ((ServletRequestAttributes) attributes).getRequest();
        String ip = firstHeaderValue(request.getHeader("X-Forwarded-For"));
        if (ip == null) {
            ip = firstHeaderValue(request.getHeader("X-Real-IP"));
        }
        if (ip == null) {
            ip = request.getRemoteAddr();
        }
        return ip != null && ip.length() > 64 ? ip.substring(0, 64) : ip;
    }

    private static String firstHeaderValue(String header) {
        if (header == null || header.trim().isEmpty()) {
            return null;
        }
        int comma = header.indexOf(',');
        String value = (comma >= 0 ? header.substring(0, comma) : header).trim();
        return value.isEmpty() ? null : value;
    }
}
