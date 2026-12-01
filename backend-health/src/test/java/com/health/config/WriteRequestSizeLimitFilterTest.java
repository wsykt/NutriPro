package com.health.config;

import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.mock.web.MockFilterChain;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.mock.web.MockHttpServletResponse;

import java.nio.charset.StandardCharsets;
import java.util.Arrays;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;

@DisplayName("写回请求体体积上限")
class WriteRequestSizeLimitFilterTest {

    private final WriteRequestSizeLimitFilter filter = new WriteRequestSizeLimitFilter();

    @Test
    @DisplayName("声明 Content-Length 超限：413，且不进入业务链路")
    void declaredTooLargeIsRejectedBeforeReading() throws Exception {
        MockHttpServletRequest request = writeRequestDeclaring(
                "/api/internal/tools-write/diet-add", WriteRequestSizeLimitFilter.MAX_WRITE_BODY_BYTES + 1);
        MockHttpServletResponse response = new MockHttpServletResponse();
        MockFilterChain chain = new MockFilterChain();

        filter.doFilter(request, response, chain);

        assertEquals(413, response.getStatus());
        assertNull(chain.getRequest(), "超限请求不能进入后续过滤器/控制器");
        assertEquals("REQUEST_BODY_TOO_LARGE", errorCode(response));
    }

    @Test
    @DisplayName("未声明长度（分块）：边读边计数，超限仍 413")
    void chunkedBodyOverLimitIsRejected() throws Exception {
        MockHttpServletRequest request = writeRequest("/api/internal/tools-write/diet-add-batch");
        byte[] big = new byte[WriteRequestSizeLimitFilter.MAX_WRITE_BODY_BYTES + 32];
        Arrays.fill(big, (byte) 'x');
        request.setContent(big);
        MockHttpServletResponse response = new MockHttpServletResponse();
        MockFilterChain chain = new MockFilterChain();

        filter.doFilter(request, response, chain);

        assertEquals(413, response.getStatus());
        assertNull(chain.getRequest());
    }

    @Test
    @DisplayName("正常体积：放行且 body 可被后续链路完整读取")
    void normalBodyPassesThrough() throws Exception {
        MockHttpServletRequest request = writeRequest("/api/ai/connector/write/confirm");
        String json = "{\"connector\":\"diet\",\"params\":{\"food_id\":3}}";
        request.setContent(json.getBytes(StandardCharsets.UTF_8));
        MockHttpServletResponse response = new MockHttpServletResponse();
        MockFilterChain chain = new MockFilterChain();

        filter.doFilter(request, response, chain);

        assertEquals(200, response.getStatus());
        assertNotNull(chain.getRequest());
        byte[] forwarded = new byte[1024];
        int n = chain.getRequest().getInputStream().read(forwarded);
        assertEquals(json, new String(forwarded, 0, n, StandardCharsets.UTF_8));
        assertEquals(json.getBytes(StandardCharsets.UTF_8).length,
                chain.getRequest().getContentLength());
    }

    @Test
    @DisplayName("不在范围内的路径不做体积限制（读接口/普通写接口不受影响）")
    void unrelatedPathIsNotLimited() throws Exception {
        MockHttpServletRequest request = writeRequestDeclaring(
                "/api/diet/add", WriteRequestSizeLimitFilter.MAX_WRITE_BODY_BYTES + 1);
        MockHttpServletResponse response = new MockHttpServletResponse();
        MockFilterChain chain = new MockFilterChain();

        filter.doFilter(request, response, chain);

        assertEquals(200, response.getStatus());
        assertNotNull(chain.getRequest());
    }

    private static MockHttpServletRequest writeRequest(String uri) {
        MockHttpServletRequest request = new MockHttpServletRequest("POST", uri);
        request.setContentType("application/json");
        return request;
    }

    /** MockHttpServletRequest 没有 setContentLength，用子类伪装"客户端声明了很大的长度"。 */
    private static MockHttpServletRequest writeRequestDeclaring(final String uri, final long declared) {
        MockHttpServletRequest request = new MockHttpServletRequest("POST", uri) {
            @Override
            public long getContentLengthLong() {
                return declared;
            }

            @Override
            public int getContentLength() {
                return (int) declared;
            }
        };
        request.setContentType("application/json");
        return request;
    }

    private static String errorCode(MockHttpServletResponse response) throws Exception {
        String body = response.getContentAsString();
        int start = body.indexOf("\"errorCode\":\"") + 13;
        int end = body.indexOf('"', start);
        return body.substring(start, end);
    }
}
