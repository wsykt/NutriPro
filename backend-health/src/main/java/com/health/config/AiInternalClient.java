package com.health.config;

import org.slf4j.MDC;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpHeaders;
import org.springframework.stereotype.Component;

import java.io.IOException;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * AI 服务（FastAPI :8002）出站调用的统一客户端（A2，2026-10-15）。
 *
 * <p>解决什么问题
 * <p>后端调用 ai_service 有两条通路，头部逻辑曾各写一半：
 * <ul>
 *   <li>RestTemplate 路径：{@link TracePropagationInterceptor} 注入 X-Trace-Id + X-Internal-Token；</li>
 *   <li>HttpURLConnection 直连路径（SSE 流式转发）： AiConsultService 手工 setRequestProperty。</li>
 * </ul>
 * 直连路径曾两个头都缺 —— ai_service 开启内部鉴权后流式咨询被 401 拒绝、
 * 流式请求在 trace 链里是断点。修复后仍是两份实现，随时可能再次漂移
 * （改一头忘另一头）。本类把「令牌 + TraceId + SSE 连接构建」收敛成一处，
 * 两条通路共用；调用方只需给出完整 URL。
 *
 * <p>无 Spring 依赖注入（仅 @Value 读配置）—— 避免与 RestClientConfig 形成循环依赖。
 */
@Component
public class AiInternalClient {

    /** 与 ai_service 的 utils/internal_auth.py 约定一致（全项目唯一出处） */
    public static final String INTERNAL_TOKEN_HEADER = "X-Internal-Token";

    /** 与 application.yml 的 health.ai-service.internal-token 对应；默认空表示不启用 */
    @Value("${health.ai-service.internal-token:}")
    private String internalToken;

    public boolean hasInternalToken() {
        return internalToken != null && !internalToken.trim().isEmpty();
    }

    /**
     * 给 RestTemplate 拦截器用：注入内部令牌 + TraceId（与 {@link #applyTo(HttpURLConnection)} 同一套逻辑）。
     * 已存在的头不覆盖（尊重调用方显式设置）。
     */
    public void applyTo(HttpHeaders headers) {
        if (hasInternalToken() && !headers.containsKey(INTERNAL_TOKEN_HEADER)) {
            headers.set(INTERNAL_TOKEN_HEADER, internalToken);
        }
        String traceId = MDC.get(TraceIdFilter.TRACE_ID_MDC);
        if (traceId != null && !traceId.trim().isEmpty()
                && !headers.containsKey(TraceIdFilter.TRACE_ID_HEADER)) {
            headers.set(TraceIdFilter.TRACE_ID_HEADER, traceId);
        }
    }

    /**
     * 给 HttpURLConnection 直连用：注入内部令牌 + TraceId。
     * 令牌为空（开发/演示环境）自动跳过，不影响联通性。
     */
    public void applyTo(HttpURLConnection conn) {
        if (hasInternalToken()) {
            conn.setRequestProperty(INTERNAL_TOKEN_HEADER, internalToken);
        }
        String traceId = MDC.get(TraceIdFilter.TRACE_ID_MDC);
        if (traceId != null && !traceId.trim().isEmpty()) {
            conn.setRequestProperty(TraceIdFilter.TRACE_ID_HEADER, traceId);
        }
    }

    /**
     * 打开一条到 AI 服务的 SSE 流式 POST 连接（URL/方法/超时/请求头/令牌/TraceId 全部就绪，
     * 请求体已写入）。调用方负责读响应流并在 finally 里 {@code disconnect()}。
     *
     * @param fullUrl 完整 URL（调用方经 RestClientConfig.getAiBaseUrl() 拼装）
     * @param body    JSON 请求体（UTF-8）
     */
    public HttpURLConnection openStream(String fullUrl, String body) throws IOException {
        return openStream(fullUrl, body, null);
    }

    /**
     * 带匿名会话凭证的流式连接。
     *
     * <p>凭证走 header：流式接口没有 body 回传通道，且 URL 会进访问日志。</p>
     */
    public HttpURLConnection openStream(String fullUrl, String body, String anonToken) throws IOException {
        URL url = new URL(fullUrl);
        HttpURLConnection conn = (HttpURLConnection) url.openConnection();
        conn.setRequestMethod("POST");
        conn.setDoOutput(true);
        conn.setConnectTimeout(5000);
        // 普通模式本地大模型生成慢，读取超时放宽至 300s（流式边生成边转发，实际首包很快）
        conn.setReadTimeout(300000);
        conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        conn.setRequestProperty("Accept", "text/event-stream");
        if (anonToken != null && !anonToken.trim().isEmpty()) {
            conn.setRequestProperty("X-Anon-Token", anonToken.trim());
        }
        applyTo(conn);
        try (OutputStream os = conn.getOutputStream()) {
            os.write(body.getBytes(StandardCharsets.UTF_8));
            os.flush();
        }
        return conn;
    }
}
