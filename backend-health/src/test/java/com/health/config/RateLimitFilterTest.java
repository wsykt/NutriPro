package com.health.config;

import com.health.security.JwtUtil;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.test.util.ReflectionTestUtils;

import javax.servlet.FilterChain;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

/**
 * 限流过滤器覆盖面对齐测试。
 *
 * <p>背景（2026-10-18）：{@code RateLimitFilter} 原本只覆盖 {@code /api/auth/**}
 * 与 {@code /api/ai/**}，文件上传接口（/api/file 前缀）完全不限流——单次 10MB 直写磁盘，
 * 认证用户可无限刷上传打满磁盘。此类"新增了有副作用的接口但忘记纳入限流"的缺口
 * 靠人眼很难发现，故用测试钉住覆盖面与 429 行为。</p>
 */
@DisplayName("限流过滤器：文件上传必须纳入限流")
class RateLimitFilterTest {

    private MockHttpServletRequest request(String uri, String bearer) {
        MockHttpServletRequest req = new MockHttpServletRequest("POST", uri);
        req.setRequestURI(uri);
        if (bearer != null) {
            req.addHeader("Authorization", bearer);
        }
        req.setRemoteAddr("10.0.0.9");
        return req;
    }

    private RateLimitFilter filter(JwtUtil jwtUtil, int max) {
        RateLimitFilter f = new RateLimitFilter(jwtUtil);
        ReflectionTestUtils.setField(f, "fileMax", max);
        ReflectionTestUtils.setField(f, "fileWindowSeconds", 600L);
        ReflectionTestUtils.setField(f, "authMax", 10);
        ReflectionTestUtils.setField(f, "authWindowSeconds", 300L);
        ReflectionTestUtils.setField(f, "aiMax", 30);
        ReflectionTestUtils.setField(f, "aiWindowSeconds", 60L);
        return f;
    }

    @Test
    @DisplayName("shouldNotFilter：/api/file/** 必须被过滤（不能跳过）")
    void filePath_isFiltered() {
        RateLimitFilter f = filter(mock(JwtUtil.class), 20);

        assertFalse(f.shouldNotFilter(request("/api/file/uploadAvatar", null)),
                "/api/file/** 必须纳入限流");
        assertFalse(f.shouldNotFilter(request("/api/ai/consult", null)));
        assertFalse(f.shouldNotFilter(request("/api/auth/login", null)));
        // 普通读接口不限流（避免误伤浏览）
        assertTrue(f.shouldNotFilter(request("/api/food/list", null)));
    }

    @Test
    @DisplayName("超过配额 → HTTP 429；配额内正常放行")
    void uploads_exceedingQuota_get429() throws Exception {
        JwtUtil jwt = mock(JwtUtil.class);
        when(jwt.getUserIdFromToken("tok-a")).thenReturn(7);
        RateLimitFilter f = filter(jwt, 2);
        FilterChain chain = mock(FilterChain.class);

        for (int i = 1; i <= 2; i++) {
            MockHttpServletResponse resp = new MockHttpServletResponse();
            f.doFilterInternal(request("/api/file/uploadAvatar", "Bearer tok-a"), resp, chain);
            assertEquals(200, resp.getStatus(), "第 " + i + " 次上传应放行");
        }

        MockHttpServletResponse blocked = new MockHttpServletResponse();
        f.doFilterInternal(request("/api/file/uploadAvatar", "Bearer tok-a"), blocked, chain);
        assertEquals(429, blocked.getStatus(), "第 3 次应被限流");
        assertTrue(blocked.getContentAsString().contains("429"));

        // 限流按用户维度隔离：另一个用户不受影响
        when(jwt.getUserIdFromToken("tok-b")).thenReturn(8);
        MockHttpServletResponse other = new MockHttpServletResponse();
        f.doFilterInternal(request("/api/file/uploadAvatar", "Bearer tok-b"), other, chain);
        assertEquals(200, other.getStatus(), "不同用户应各自独立计数");
    }

    @Test
    @DisplayName("文件限流与 AI 限流互不串桶")
    void fileAndAi_bucketsAreIndependent() throws Exception {
        JwtUtil jwt = mock(JwtUtil.class);
        when(jwt.getUserIdFromToken("tok")).thenReturn(9);
        RateLimitFilter f = filter(jwt, 1);
        FilterChain chain = mock(FilterChain.class);

        // 文件配额用满
        f.doFilterInternal(request("/api/file/uploadAvatar", "Bearer tok"), new MockHttpServletResponse(), chain);
        MockHttpServletResponse fileAgain = new MockHttpServletResponse();
        f.doFilterInternal(request("/api/file/uploadAvatar", "Bearer tok"), fileAgain, chain);
        assertEquals(429, fileAgain.getStatus());

        // AI 配额（默认 30）不受文件桶影响
        MockHttpServletResponse ai = new MockHttpServletResponse();
        f.doFilterInternal(request("/api/ai/consult", "Bearer tok"), ai, chain);
        assertEquals(200, ai.getStatus(), "AI 限流不应被文件上传计数影响");
    }
}
