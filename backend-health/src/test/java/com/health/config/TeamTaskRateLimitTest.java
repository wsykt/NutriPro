package com.health.config;

import com.health.security.JwtUtil;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.test.util.ReflectionTestUtils;

import javax.servlet.FilterChain;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

/**
 * 团队任务提交的独立限流桶：只拦 POST，GET 状态查询不受影响。
 */
@DisplayName("限流过滤器：团队任务提交独立限流")
class TeamTaskRateLimitTest {

    private MockHttpServletRequest request(String method, String uri, String bearer) {
        MockHttpServletRequest req = new MockHttpServletRequest(method, uri);
        req.setRequestURI(uri);
        if (bearer != null) {
            req.addHeader("Authorization", bearer);
        }
        req.setRemoteAddr("10.0.0.9");
        return req;
    }

    private RateLimitFilter filter(JwtUtil jwtUtil) {
        RateLimitFilter f = new RateLimitFilter(jwtUtil);
        ReflectionTestUtils.setField(f, "teamMax", 1);
        ReflectionTestUtils.setField(f, "teamWindowSeconds", 60L);
        ReflectionTestUtils.setField(f, "aiMax", 30);
        ReflectionTestUtils.setField(f, "aiWindowSeconds", 60L);
        ReflectionTestUtils.setField(f, "authMax", 10);
        ReflectionTestUtils.setField(f, "authWindowSeconds", 300L);
        ReflectionTestUtils.setField(f, "fileMax", 20);
        ReflectionTestUtils.setField(f, "fileWindowSeconds", 600L);
        return f;
    }

    @Test
    @DisplayName("同一用户第二次 POST /api/ai/team/tasks → 429")
    void secondSubmitBySameUserIsThrottled() throws Exception {
        JwtUtil jwt = mock(JwtUtil.class);
        when(jwt.getUserIdFromToken("tok-a")).thenReturn(7);
        RateLimitFilter f = filter(jwt);
        FilterChain chain = mock(FilterChain.class);

        MockHttpServletResponse first = new MockHttpServletResponse();
        f.doFilterInternal(request("POST", "/api/ai/team/tasks", "Bearer tok-a"), first, chain);
        assertEquals(200, first.getStatus());

        MockHttpServletResponse second = new MockHttpServletResponse();
        f.doFilterInternal(request("POST", "/api/ai/team/tasks", "Bearer tok-a"), second, chain);
        assertEquals(429, second.getStatus());
    }

    @Test
    @DisplayName("不同用户各自独立计数")
    void differentUsersHaveIndependentBuckets() throws Exception {
        JwtUtil jwt = mock(JwtUtil.class);
        when(jwt.getUserIdFromToken("tok-a")).thenReturn(7);
        when(jwt.getUserIdFromToken("tok-b")).thenReturn(8);
        RateLimitFilter f = filter(jwt);
        FilterChain chain = mock(FilterChain.class);

        f.doFilterInternal(request("POST", "/api/ai/team/tasks", "Bearer tok-a"),
                new MockHttpServletResponse(), chain);
        MockHttpServletResponse blocked = new MockHttpServletResponse();
        f.doFilterInternal(request("POST", "/api/ai/team/tasks", "Bearer tok-a"), blocked, chain);
        assertEquals(429, blocked.getStatus());

        MockHttpServletResponse other = new MockHttpServletResponse();
        f.doFilterInternal(request("POST", "/api/ai/team/tasks", "Bearer tok-b"), other, chain);
        assertEquals(200, other.getStatus(), "其他用户不应被该用户的团队任务计数影响");
    }

    @Test
    @DisplayName("GET 状态查询不受团队提交桶限制")
    void getStatusIsNotAffectedByTeamBucket() throws Exception {
        JwtUtil jwt = mock(JwtUtil.class);
        when(jwt.getUserIdFromToken("tok-a")).thenReturn(7);
        RateLimitFilter f = filter(jwt);
        FilterChain chain = mock(FilterChain.class);

        f.doFilterInternal(request("POST", "/api/ai/team/tasks", "Bearer tok-a"),
                new MockHttpServletResponse(), chain);
        MockHttpServletResponse blocked = new MockHttpServletResponse();
        f.doFilterInternal(request("POST", "/api/ai/team/tasks", "Bearer tok-a"), blocked, chain);
        assertEquals(429, blocked.getStatus());

        MockHttpServletResponse statusQuery = new MockHttpServletResponse();
        f.doFilterInternal(request("GET", "/api/ai/team/tasks/task-abc", "Bearer tok-a"),
                statusQuery, chain);
        assertEquals(200, statusQuery.getStatus(), "GET 状态查询应走 AI 桶而不是团队提交桶");
    }
}
