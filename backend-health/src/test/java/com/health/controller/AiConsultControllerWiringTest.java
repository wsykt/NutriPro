package com.health.controller;

import com.health.service.AiConsultService;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.web.bind.annotation.PostMapping;

import java.lang.reflect.Method;
import java.util.Arrays;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.mock;

/**
 * 「Service 方法写了但没接线」回归防护。
 *
 * <p>2026-10-18 实测缺陷：{@code AiConsultService.voiceIntent()} 早已实现，
 * 但 {@code AiConsultController} 没有任何映射指向它，前端调
 * {@code POST /api/ai/voice/intent} 得到 404，catch 后静默降级成"直接用原始转写文本"，
 * 语音能力路由整条链路实际从未生效。此类缺陷编译、单测、e2e 都可能全绿
 * （因为测试直接测 service），只有"接口真的存在"这一层没人检查。</p>
 *
 * <p>本测试不启动 Spring 上下文，只反射校验映射声明，成本极低。</p>
 */
@DisplayName("AI 控制器接线：语音意图端点必须存在")
class AiConsultControllerWiringTest {

    @Test
    @DisplayName("AiConsultController 必须暴露 POST /api/ai/voice/intent")
    void voiceIntentEndpoint_exists() {
        boolean found = Arrays.stream(AiConsultController.class.getDeclaredMethods())
                .map(m -> m.getAnnotation(PostMapping.class))
                .filter(a -> a != null)
                .flatMap(a -> Arrays.stream(a.value()))
                .anyMatch("/voice/intent"::equals);

        assertTrue(found,
                "缺少 @PostMapping(\"/voice/intent\")：AiConsultService.voiceIntent() 未被任何端点使用，"
                        + "前端语音意图会 404 并静默降级");
    }

    @Test
    @DisplayName("Service 侧 voiceIntent 方法仍存在（端点不能指向空气）")
    void voiceIntentServiceMethod_exists() throws NoSuchMethodException {
        Method m = AiConsultService.class.getMethod("voiceIntent", String.class);
        assertNotNull(m);
        // 仅用于说明依赖关系，避免 mock 未使用告警
        assertNotNull(mock(AiConsultService.class));
    }
}
