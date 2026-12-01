package com.health.config;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

import javax.servlet.FilterChain;
import javax.servlet.ReadListener;
import javax.servlet.ServletException;
import javax.servlet.ServletInputStream;
import javax.servlet.http.HttpServletRequest;
import javax.servlet.http.HttpServletRequestWrapper;
import javax.servlet.http.HttpServletResponse;
import java.io.BufferedReader;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStreamReader;
import java.nio.charset.Charset;
import java.nio.charset.StandardCharsets;

/**
 * 写回端点请求体体积上限（docs/226，T02）。
 *
 * <p>覆盖：{@code /api/internal/tools-write/**} 与 {@code /api/ai/connector/write/**}。
 * 这两类端点的 body 都会整体解析成对象，没有上限时一个超大 JSON 就能把内存吃掉。
 * 批量条数、数值范围此前已有校验，这里只补"体积"这一项。</p>
 *
 * <p>实现上先看 Content-Length（能提前拒绝，不用读包），再对无长度/分块传输的请求
 * 边读边计数，超过 {@value #MAX_WRITE_BODY_BYTES} 字节立即中止并返回 413。
 * 通过校验的 body 会被缓存下来交给后续链路（这些请求体积本来就小）。</p>
 */
@Component
public class WriteRequestSizeLimitFilter extends OncePerRequestFilter {

    private static final Logger log = LoggerFactory.getLogger(WriteRequestSizeLimitFilter.class);

    /** 单个写回请求体上限：64KB（批量上限 20 条，正常请求远小于此值）。 */
    static final int MAX_WRITE_BODY_BYTES = 64 * 1024;

    private static final String[] LIMITED_PATHS = {
            "/api/internal/tools-write/",
            "/api/ai/connector/write/"
    };

    @Override
    protected boolean shouldNotFilter(HttpServletRequest request) {
        String uri = request.getRequestURI();
        if (uri == null) {
            return true;
        }
        for (String prefix : LIMITED_PATHS) {
            if (uri.startsWith(prefix)) {
                return false;
            }
        }
        return true;
    }

    @Override
    protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response,
                                    FilterChain filterChain) throws ServletException, IOException {
        byte[] body;
        try {
            body = readLimited(request);
        } catch (BodyTooLargeException e) {
            log.warn("写回请求体过大，已拒绝: uri={}, {}", request.getRequestURI(), e.getMessage());
            response.setStatus(413);
            response.setContentType("application/json;charset=UTF-8");
            response.getWriter().write("{\"code\":413,\"errorCode\":\"REQUEST_BODY_TOO_LARGE\","
                    + "\"message\":\"请求体过大（上限 " + MAX_WRITE_BODY_BYTES + " 字节）\"}");
            return;
        }
        filterChain.doFilter(new CachedBodyRequest(request, body), response);
    }

    private static byte[] readLimited(HttpServletRequest request) throws IOException {
        long declared = request.getContentLengthLong();
        if (declared > MAX_WRITE_BODY_BYTES) {
            throw new BodyTooLargeException("Content-Length=" + declared);
        }
        ByteArrayOutputStream buffer = new ByteArrayOutputStream(
                declared > 0 ? (int) declared : 512);
        byte[] chunk = new byte[4096];
        int read;
        int total = 0;
        ServletInputStream in = request.getInputStream();
        while ((read = in.read(chunk)) != -1) {
            total += read;
            if (total > MAX_WRITE_BODY_BYTES) {
                throw new BodyTooLargeException("实际读取超过上限");
            }
            buffer.write(chunk, 0, read);
        }
        return buffer.toByteArray();
    }

    private static final class BodyTooLargeException extends IOException {
        BodyTooLargeException(String message) {
            super(message);
        }
    }

    /** 把已读出的 body 重新挂回请求，后续 @RequestBody 仍能正常反序列化。 */
    private static final class CachedBodyRequest extends HttpServletRequestWrapper {
        private final byte[] body;

        CachedBodyRequest(HttpServletRequest request, byte[] body) {
            super(request);
            this.body = body;
        }

        @Override
        public ServletInputStream getInputStream() {
            ByteArrayInputStream source = new ByteArrayInputStream(body);
            return new ServletInputStream() {
                @Override
                public boolean isFinished() {
                    return source.available() == 0;
                }

                @Override
                public boolean isReady() {
                    return true;
                }

                @Override
                public void setReadListener(ReadListener readListener) {
                    // 同步读取，不需要异步回调
                }

                @Override
                public int read() {
                    return source.read();
                }

                @Override
                public int read(byte[] b, int off, int len) {
                    return source.read(b, off, len);
                }
            };
        }

        @Override
        public BufferedReader getReader() {
            String encoding = getCharacterEncoding();
            Charset charset = encoding != null ? Charset.forName(encoding) : StandardCharsets.UTF_8;
            return new BufferedReader(new InputStreamReader(getInputStream(), charset));
        }

        @Override
        public int getContentLength() {
            return body.length;
        }

        @Override
        public long getContentLengthLong() {
            return body.length;
        }
    }
}
