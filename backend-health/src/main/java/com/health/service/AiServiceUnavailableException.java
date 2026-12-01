package com.health.service;

/**
 * 上游 AI 服务不可用（未启动 / 超时 / 模型调用失败）。
 *
 * <p>为什么要有这个异常：以前 {@code callAiService} 失败时返回一句
 * "⚠️ AI 服务未启动…"当作正文，上层再包成 HTTP 200。结果是
 * **模型根本没跑，接口却报成功** —— 前端当正常回答展示，历史里还多一条假对话。</p>
 *
 * <p>现在统一抛这个异常，由 Controller 转成 503：状态诚实，提示语不变。</p>
 */
public class AiServiceUnavailableException extends RuntimeException {

    public AiServiceUnavailableException(String message, Throwable cause) {
        super(message, cause);
    }
}
