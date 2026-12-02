package com.health.config;

import org.apache.http.client.config.RequestConfig;
import org.apache.http.impl.client.CloseableHttpClient;
import org.apache.http.impl.client.HttpClientBuilder;
import org.apache.http.impl.conn.PoolingHttpClientConnectionManager;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.client.HttpComponentsClientHttpRequestFactory;
import org.springframework.web.client.RestTemplate;

import javax.annotation.PreDestroy;
import java.util.Collections;

@Configuration
public class RestClientConfig {

    /**
     * AI 调用共用连接池（docs/210 §5.3 建议值：总 40 / 每路由 20）。
     *
     * <p>此前使用 Apache 默认池（总 20、每路由 2）且没有连接租借超时
     * （默认 -1，无限等待）：AI 稍慢时请求会在租借阶段排队，错误还表现为
     * 通用超时而不是"池满"。这里显式配置池大小与租借超时，让瓶颈可观测。</p>
     */
    private static final int MAX_TOTAL_CONNECTIONS = 40;
    private static final int MAX_CONNECTIONS_PER_ROUTE = 20;
    private static final int CONNECTION_REQUEST_TIMEOUT_MS = 5000;

    private final PoolingHttpClientConnectionManager connectionManager = buildConnectionManager();

    private static PoolingHttpClientConnectionManager buildConnectionManager() {
        PoolingHttpClientConnectionManager manager = new PoolingHttpClientConnectionManager();
        manager.setMaxTotal(MAX_TOTAL_CONNECTIONS);
        manager.setDefaultMaxPerRoute(MAX_CONNECTIONS_PER_ROUTE);
        return manager;
    }

    @PreDestroy
    public void closeConnectionManager() {
        connectionManager.close();
    }

    /** AI 服务 URL，从配置文件读取，默认 localhost:8002 */
    @Value("${health.ai-service.url:http://localhost:8002}")
    private String aiServiceUrl;

    /** API 版本路径，从配置文件读取，默认 /api/v1 */
    @Value("${health.ai-service.api-prefix:/api/v1}")
    private String apiPrefix;

    /**
     * 出站拦截器：把 TraceId 与内部令牌透传给 AI 服务。
     *
     * 这是「端到端链路」的最后一环 —— 缺了它，后端日志里的 traceId
     * 与 AI 服务记录的 traceId 是两串不同的 ID，无法串起来定位问题。
     */
    private final TracePropagationInterceptor tracePropagationInterceptor;

    public RestClientConfig(TracePropagationInterceptor tracePropagationInterceptor) {
        this.tracePropagationInterceptor = tracePropagationInterceptor;
    }

    /**
     * AI 服务专用 RestTemplate Bean（普通模式）。
     * 普通模式走本地大模型（Ollama qwen2.5-7b），生成慢，需 300s 读取超时；
     * 5s 连接超时，300s 读取超时。
     */
    @Bean("aiRestTemplate")
    public RestTemplate aiRestTemplate() {
        return buildRestTemplate(5000, 300000);
    }

    /**
     * 高性能模式专用 RestTemplate（云端 DeepSeek，速度快）。
     * 5s 连接超时，30s 读取超时。
     */
    @Bean("aiRestTemplateFast")
    public RestTemplate aiRestTemplateFast() {
        return buildRestTemplate(5000, 30000);
    }

    /**
     * 长文本生成专用 RestTemplate（如科普文章母稿）。
     * 本地 Ollama 生成长文（800~3000字）耗时超过 30s，需要更长读取超时。
     * 5s 连接超时，300s 读取超时（B方案双模型流水线实测约 156s：本地框架+云端外扩+本地校验）。
     */
    @Bean("aiRestTemplateLong")
    public RestTemplate aiRestTemplateLong() {
        return buildRestTemplate(5000, 300000);
    }

    /**
     * 用共享连接池构建 RestTemplate：池大小由 {@link #buildConnectionManager()} 决定，
     * 单次请求的租借等待上限为 {@link #CONNECTION_REQUEST_TIMEOUT_MS}。
     */
    private RestTemplate buildRestTemplate(int connectTimeoutMs, int socketTimeoutMs) {
        RequestConfig requestConfig = RequestConfig.custom()
                .setConnectTimeout(connectTimeoutMs)
                .setConnectionRequestTimeout(CONNECTION_REQUEST_TIMEOUT_MS)
                .setSocketTimeout(socketTimeoutMs)
                .build();
        CloseableHttpClient httpClient = HttpClientBuilder.create()
                .setConnectionManager(connectionManager)
                // 三个 RestTemplate 共用同一个池：任一客户端关闭时不得连带关闭池
                .setConnectionManagerShared(true)
                .setDefaultRequestConfig(requestConfig)
                .build();
        RestTemplate template = new RestTemplate(new HttpComponentsClientHttpRequestFactory(httpClient));
        template.setInterceptors(Collections.singletonList(tracePropagationInterceptor));
        return template;
    }

    /**
     * 获取完整的 AI 服务 API 基础 URL，格式为 http://host:port/apiPrefix。
     */
    public String getAiBaseUrl() {
        return aiServiceUrl + apiPrefix;
    }
}
