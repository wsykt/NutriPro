package com.health.service;

import com.health.controller.AiConsultController;
import com.health.entity.User;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.Authentication;

import java.util.LinkedHashMap;
import java.util.Map;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 写回确认的身份来源测试（docs/214 / docs/226，T01）。
 *
 * <p>提议卡片在客户端手里，模型/文档注入也可能把 {@code user_id} 塞进请求体。
 * 这里验证 Java 层在转发给 ai_service 之前，客户端给的 user_id / actor_id
 * 一律被剥离并改写为认证身份——"请求体中的 actor 不得生效"。</p>
 *
 * <p>放在 {@code com.health.service} 包内是因为
 * {@link AiChatClientService.UpstreamResult} 的构造器是包内可见的。</p>
 */
@DisplayName("写回确认：客户端身份不可伪造")
class AiWriteConfirmIdentityTest {

    @Test
    @DisplayName("请求体与 params 里的 user_id/actor_id 被剥离，改用登录身份")
    void confirmWriteStripsClientSuppliedIdentity() {
        AiChatClientService client = mock(AiChatClientService.class);
        when(client.postForMapWithStatus(eq("/connector/write/confirm"), any(), any()))
                .thenReturn(new AiChatClientService.UpstreamResult(200, new LinkedHashMap<>()));
        AiConsultController controller = new AiConsultController(
                null, null, client, null, null, null, null, null, null);

        Map<String, Object> params = new LinkedHashMap<>();
        params.put("user_id", 99);
        params.put("actor_id", 99);
        params.put("food_id", 3);
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("connector", "diet");
        body.put("user_id", 99);
        body.put("actor_id", 99);
        body.put("actorId", 99);
        body.put("params", params);

        controller.confirmWrite(auth(7), null, body);

        @SuppressWarnings("unchecked")
        ArgumentCaptor<Map<String, Object>> captor = ArgumentCaptor.forClass(Map.class);
        verify(client).postForMapWithStatus(eq("/connector/write/confirm"), captor.capture(), any());

        Map<String, Object> forwarded = captor.getValue();
        assertEquals(7, forwarded.get("user_id"), "user_id 必须由本层注入");
        assertEquals(7, forwarded.get("actor_id"), "actor_id 必须是登录用户而不是请求体");
        assertFalse(forwarded.containsKey("actorId"), "驼峰别名也要剥掉");

        @SuppressWarnings("unchecked")
        Map<String, Object> forwardedParams = (Map<String, Object>) forwarded.get("params");
        assertFalse(forwardedParams.containsKey("user_id"));
        assertFalse(forwardedParams.containsKey("actor_id"));
        assertTrue(forwardedParams.containsKey("food_id"));
    }

    private static Authentication auth(int userId) {
        User user = new User();
        user.setUserId(userId);
        user.setUsername("user-" + userId);
        return new UsernamePasswordAuthenticationToken(user, null);
    }
}
