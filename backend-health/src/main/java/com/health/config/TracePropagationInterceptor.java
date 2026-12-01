package com.health.config;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.HttpRequest;
import org.springframework.http.client.ClientHttpRequestExecution;
import org.springframework.http.client.ClientHttpRequestInterceptor;
import org.springframework.http.client.ClientHttpResponse;
import org.springframework.stereotype.Component;

import java.io.IOException;

/**
 * 出站请求透传拦截器：把当前请求的 TraceId 与内部令牌带到 AI 服务。
 *
 * <p>解决什么问题
 * <p>改造前链路是「断在半路」的：{@link TraceIdFilter} 只在后端入口生成 traceId 并写入
 * MDC，日志与响应头都能看到它；但后端调用 ai_service 时**没有把它带过去**。
 * 于是用户投诉「AI 答得不对」时，你只能看到 AI 服务那一段记录，
 * 无法把「前端请求 → 后端鉴权/取用户档案 → AI 检索 → 模型调用 → 护栏裁决」
 * 拼成一条完整链路 —— 定位只能靠猜。
 *
 * <p>本拦截器把它接上：ai_service 的 trace_id 中间件会优先采用上游传入的
 * {@code X-Trace-Id}，两端因此共用同一个 ID。
 *
 * <p>A2（2026-10-15）：头部注入逻辑已收敛到 {@link AiInternalClient}，
 * 与 HttpURLConnection 直连路径（SSE 流式转发）共用同一处实现 ——
 * 修复前两条通路各写一半，直连路径曾整条被 401 拒绝。
 * 本类现在只是薄壳，保留类名与调用点不变。
 */
@Component
public class TracePropagationInterceptor implements ClientHttpRequestInterceptor {

    private final AiInternalClient aiInternalClient;

    @Autowired
    public TracePropagationInterceptor(AiInternalClient aiInternalClient) {
        this.aiInternalClient = aiInternalClient;
    }

    @Override
    public ClientHttpResponse intercept(HttpRequest request, byte[] body,
                                        ClientHttpRequestExecution execution) throws IOException {
        aiInternalClient.applyTo(request.getHeaders());
        return execution.execute(request, body);
    }

    /** 供测试断言用：当前配置是否已注入内部令牌 */
    boolean hasInternalToken() {
        return aiInternalClient.hasInternalToken();
    }
}
