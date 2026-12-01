package com.health.config;

import org.apache.http.client.config.RequestConfig;
import org.apache.http.impl.client.CloseableHttpClient;
import org.apache.http.impl.client.HttpClientBuilder;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.client.HttpComponentsClientHttpRequestFactory;
import org.springframework.web.client.RestTemplate;

import java.util.Collections;

@Configuration
public class RestClientConfig {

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
        RequestConfig requestConfig = RequestConfig.custom()
                .setConnectTimeout(5000)
                .setSocketTimeout(300000)
                .build();
        CloseableHttpClient httpClient = HttpClientBuilder.create()
                .setDefaultRequestConfig(requestConfig)
                .build();
        RestTemplate template = new RestTemplate(new HttpComponentsClientHttpRequestFactory(httpClient));
        template.setInterceptors(Collections.singletonList(tracePropagationInterceptor));
        return template;
    }

    /**
     * 高性能模式专用 RestTemplate（云端 DeepSeek，速度快）。
     * 5s 连接超时，30s 读取超时。
     */
    @Bean("aiRestTemplateFast")
    public RestTemplate aiRestTemplateFast() {
        RequestConfig requestConfig = RequestConfig.custom()
                .setConnectTimeout(5000)
                .setSocketTimeout(30000)
                .build();
        CloseableHttpClient httpClient = HttpClientBuilder.create()
                .setDefaultRequestConfig(requestConfig)
                .build();
        RestTemplate template = new RestTemplate(new HttpComponentsClientHttpRequestFactory(httpClient));
        template.setInterceptors(Collections.singletonList(tracePropagationInterceptor));
        return template;
    }

    /**
     * 长文本生成专用 RestTemplate（如科普文章母稿）。
     * 本地 Ollama 生成长文（800~3000字）耗时超过 30s，需要更长读取超时。
     * 5s 连接超时，300s 读取超时（B方案双模型流水线实测约 156s：本地框架+云端外扩+本地校验）。
     */
    @Bean("aiRestTemplateLong")
    public RestTemplate aiRestTemplateLong() {
        RequestConfig requestConfig = RequestConfig.custom()
                .setConnectTimeout(5000)
                .setSocketTimeout(300000)
                .build();
        CloseableHttpClient httpClient = HttpClientBuilder.create()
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
