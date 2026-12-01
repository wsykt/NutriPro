package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.UUID;

/**
 * 操作人短时签名断言（团队任务入口，2026-11-15）。
 *
 * <p>为什么需要
 * <p>Java 入口是 actor 的<b>唯一来源</b>（JWT principal）。调用 Python 团队任务
 * 服务时不能再用裸 {@code X-Actor-Id} 头——那等于"客户端传个头就当认证"。
 * 这里用 Java 侧持有的内部令牌对 {@code actor_id/subject_id/iat/exp/nonce/trace_id}
 * 做 HMAC-SHA256 签名，Python 侧只接受签名有效且未过期的断言。</p>
 *
 * <p>算法与 Python {@code ai_service/utils/actor_assertion.py} 对齐：
 * {@code base64url(payloadJson) + "." + base64url(HMAC-SHA256(key, "team-actor-v1:" + payloadB64))}。
 * 密钥复用 {@code health.ai-service.internal-token}，用域分离字符串区分用途。</p>
 */
@Component
public class TeamActorAssertion {

    /** 域分离前缀：同一密钥不同用途，避免签名被跨场景复用 */
    private static final String SIGNING_DOMAIN = "team-actor-v1:";

    private static final String HMAC_ALGORITHM = "HmacSHA256";

    /** 断言有效期（秒）：只覆盖一次 Java → Python 调用，不用于长任务 */
    private static final long TTL_SECONDS = 60L;

    private final String secret;
    private final ObjectMapper objectMapper = new ObjectMapper();

    public TeamActorAssertion(@Value("${health.ai-service.internal-token:}") String secret) {
        this.secret = secret;
    }

    /** 内部令牌是否已配置；未配置时入口 fail-closed。 */
    public boolean isConfigured() {
        return secret != null && !secret.trim().isEmpty();
    }

    /**
     * 生成操作人断言。
     *
     * @param actorId   当前登录用户 id（来自 JWT principal）
     * @param subjectId 数据归属人 id（本人或已确认代管对象）
     * @param traceId   链路 id，可为 null（payload 中记为空的 trace_id）
     */
    public String mint(int actorId, int subjectId, String traceId) {
        if (!isConfigured()) {
            throw new IllegalStateException("内部调用令牌未配置");
        }
        long now = System.currentTimeMillis() / 1000L;
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("actor_id", actorId);
        payload.put("subject_id", subjectId);
        payload.put("iat", now);
        payload.put("exp", now + TTL_SECONDS);
        payload.put("nonce", UUID.randomUUID().toString().replace("-", ""));
        payload.put("trace_id", traceId == null ? "" : traceId);

        String payloadJson;
        try {
            payloadJson = objectMapper.writeValueAsString(payload);
        } catch (Exception e) {
            throw new IllegalStateException("无法生成操作人断言", e);
        }
        String payloadB64 = base64Url(payloadJson.getBytes(StandardCharsets.UTF_8));
        String signature = base64Url(hmacSha256(SIGNING_DOMAIN + payloadB64));
        return payloadB64 + "." + signature;
    }

    private byte[] hmacSha256(String input) {
        try {
            Mac mac = Mac.getInstance(HMAC_ALGORITHM);
            mac.init(new SecretKeySpec(secret.getBytes(StandardCharsets.UTF_8), HMAC_ALGORITHM));
            return mac.doFinal(input.getBytes(StandardCharsets.UTF_8));
        } catch (Exception e) {
            throw new IllegalStateException("无法生成操作人断言", e);
        }
    }

    private static String base64Url(byte[] bytes) {
        return Base64.getUrlEncoder().withoutPadding().encodeToString(bytes);
    }
}
