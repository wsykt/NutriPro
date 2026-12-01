package com.health.config;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpHeaders;

import java.lang.reflect.Field;

import static org.junit.jupiter.api.Assertions.*;

/**
 * AiInternalClient 单测（A2）：两条通路共用的头部注入逻辑。
 *
 * 覆盖审计项 C3 的一半：头部注入契约（有令牌带头/无令牌不带头/
 * 不覆盖调用方已设置的头）—— 用反射注入令牌，不起 Spring 容器。
 */
class AiInternalClientTest {

    private AiInternalClient client;

    @BeforeEach
    void setUp() {
        client = new AiInternalClient();
    }

    private void setToken(String token) throws Exception {
        Field f = AiInternalClient.class.getDeclaredField("internalToken");
        f.setAccessible(true);
        f.set(client, token);
    }

    @Test
    @DisplayName("no token -> no X-Internal-Token header")
    void noToken_noHeader() {
        HttpHeaders headers = new HttpHeaders();
        client.applyTo(headers);
        assertFalse(headers.containsKey(AiInternalClient.INTERNAL_TOKEN_HEADER));
        assertFalse(client.hasInternalToken());
    }

    @Test
    @DisplayName("with token -> X-Internal-Token injected")
    void withToken_injectsHeader() throws Exception {
        setToken("dev-local-internal-token-2026");
        HttpHeaders headers = new HttpHeaders();
        client.applyTo(headers);
        assertEquals("dev-local-internal-token-2026",
                headers.getFirst(AiInternalClient.INTERNAL_TOKEN_HEADER));
        assertTrue(client.hasInternalToken());
    }

    @Test
    @DisplayName("blank token treated as unconfigured")
    void blankToken_unconfigured() throws Exception {
        setToken("   ");
        assertFalse(client.hasInternalToken());
    }

    @Test
    @DisplayName("caller-set header not overwritten")
    void callerHeader_notOverwritten() throws Exception {
        setToken("server-token");
        HttpHeaders headers = new HttpHeaders();
        headers.set(AiInternalClient.INTERNAL_TOKEN_HEADER, "caller-token");
        client.applyTo(headers);
        assertEquals("caller-token",
                headers.getFirst(AiInternalClient.INTERNAL_TOKEN_HEADER));
    }
}
