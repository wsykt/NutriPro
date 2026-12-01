package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * 操作人断言的格式与算法自洽性（与 Python 侧同一套规则）。
 */
@DisplayName("操作人断言：格式、签名与密钥缺失")
class TeamActorAssertionTest {

    private final ObjectMapper objectMapper = new ObjectMapper();

    @Test
    @DisplayName("mint 结果为两段 base64url，且签名可用同一密钥验证")
    void mintProducesVerifiableTwoPartToken() throws Exception {
        TeamActorAssertion assertion = new TeamActorAssertion("test-secret");

        String token = assertion.mint(101, 202, "trace-1");
        String[] parts = token.split("\\.");
        assertEquals(2, parts.length);

        Map<String, Object> payload = objectMapper.readValue(
                new String(Base64.getUrlDecoder().decode(parts[0]), StandardCharsets.UTF_8),
                Map.class);
        assertEquals(101, ((Number) payload.get("actor_id")).intValue());
        assertEquals(202, ((Number) payload.get("subject_id")).intValue());
        assertEquals("trace-1", payload.get("trace_id"));
        assertTrue(((Number) payload.get("exp")).longValue()
                >= ((Number) payload.get("iat")).longValue() + 60L);

        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec("test-secret".getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
        String expected = Base64.getUrlEncoder().withoutPadding().encodeToString(
                mac.doFinal(("team-actor-v1:" + parts[0]).getBytes(StandardCharsets.UTF_8)));
        assertEquals(expected, parts[1]);
    }

    @Test
    @DisplayName("同一输入两次 mint 的 nonce 不同")
    void nonceIsUniquePerMint() throws Exception {
        TeamActorAssertion assertion = new TeamActorAssertion("test-secret");

        String first = assertion.mint(101, 202, null);
        String second = assertion.mint(101, 202, null);

        assertNotEquals(first, second);
        Map<String, Object> firstPayload = objectMapper.readValue(
                new String(Base64.getUrlDecoder().decode(first.split("\\.")[0]),
                        StandardCharsets.UTF_8), Map.class);
        Map<String, Object> secondPayload = objectMapper.readValue(
                new String(Base64.getUrlDecoder().decode(second.split("\\.")[0]),
                        StandardCharsets.UTF_8), Map.class);
        assertNotEquals(firstPayload.get("nonce"), secondPayload.get("nonce"));
        assertEquals("", firstPayload.get("trace_id"), "traceId 为空时应写空字符串");
    }

    @Test
    @DisplayName("secret 为空：mint 抛 IllegalStateException")
    void blankSecretFailsClosed() {
        TeamActorAssertion blank = new TeamActorAssertion("");
        TeamActorAssertion missing = new TeamActorAssertion(null);

        assertFalse(blank.isConfigured());
        assertFalse(missing.isConfigured());
        assertThrows(IllegalStateException.class, () -> blank.mint(101, 101, null));
        assertThrows(IllegalStateException.class, () -> missing.mint(101, 101, null));
    }

    @Test
    @DisplayName("已配置密钥：isConfigured=true")
    void configuredSecretIsReported() {
        assertTrue(new TeamActorAssertion("test-secret").isConfigured());
    }
}
