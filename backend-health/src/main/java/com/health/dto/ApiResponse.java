package com.health.dto;

public class ApiResponse<T> {
    private int code;
    private String message;
    private T data;

    /**
     * 业务错误码（机器可读），成功时为 null。
     *
     * 与 code 的分工：code 是 HTTP 状态（大类），errorCode 是具体原因。
     * 前端应该按 errorCode 分支，而不是匹配 message 文案 —— 文案是给人看的，
     * 会改；errorCode 是协议的一部分，不能随便动。
     */
    private String errorCode;

    /**
     * 失败时关联的生成任务 ID（docs/142）。
     *
     * <p>为什么单独给字段而不是塞进 message：前端要拿它去重试。
     * 从人话里正则抠 ID，等于把文案当协议 —— 文案一改前端就断。</p>
     */
    private String generationId;

    public ApiResponse() {}

    public ApiResponse(int code, String message, T data) {
        this.code = code;
        this.message = message;
        this.data = data;
    }

    public static <T> ApiResponse<T> success(T data) {
        return new ApiResponse<>(200, "success", data);
    }

    public static <T> ApiResponse<T> success(String message, T data) {
        return new ApiResponse<>(200, message, data);
    }

    public static <T> ApiResponse<T> error(String message) {
        return new ApiResponse<>(500, message, null);
    }

    public static <T> ApiResponse<T> error(int code, String message) {
        return new ApiResponse<>(code, message, null);
    }

    /** 带业务错误码的失败响应 */
    public static <T> ApiResponse<T> error(int code, String errorCode, String message) {
        ApiResponse<T> r = new ApiResponse<>(code, message, null);
        r.errorCode = errorCode;
        return r;
    }

    /** 带任务 ID 的失败响应：让调用方能直接拿它重试 */
    public static <T> ApiResponse<T> error(int code, String errorCode, String message, String generationId) {
        ApiResponse<T> r = error(code, errorCode, message);
        r.generationId = generationId;
        return r;
    }

    public int getCode() { return code; }
    public void setCode(int code) { this.code = code; }
    public String getMessage() { return message; }
    public void setMessage(String message) { this.message = message; }
    public T getData() { return data; }
    public void setData(T data) { this.data = data; }
    public String getErrorCode() { return errorCode; }
    public void setErrorCode(String errorCode) { this.errorCode = errorCode; }
    public String getGenerationId() { return generationId; }
    public void setGenerationId(String generationId) { this.generationId = generationId; }
}
