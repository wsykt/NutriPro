package com.health.service;

import com.health.entity.*;
import com.health.repository.*;
import com.health.util.CircuitBreaker;
import com.health.config.AiInternalClient;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.security.AccessAction;
import com.health.security.SubjectAccessDecision;
import com.health.security.SubjectAccessDeniedException;
import com.health.security.SubjectAccessPolicy;
import com.health.security.SubjectAccessService;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.stereotype.Service;
import org.springframework.web.servlet.mvc.method.annotation.SseEmitter;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.nio.charset.StandardCharsets;
import java.time.LocalDate;
import java.time.format.DateTimeFormatter;
import java.util.*;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.atomic.AtomicReference;

/**
 * AI 健康咨询域：同步咨询 / 流式咨询。
 *
 * 从原 AiChatService 拆分出的「咨询域」：
 * - consult：完整链路（健康快照 + RAG 检索 + 系统提示词 + AI 调用 + 记录落库）
 * - consultStream：SSE 流式转发（HttpURLConnection 逐行透传 AI 服务事件）
 *
 * 注意：consult 方法【不】持有事务 —— 只读查询、RAG 检索与最长 30s 的 AI HTTP 调用
 * 均在无事务状态下执行（避免 SQLite 单写者下长事务阻塞所有写操作），仅在最后通过
 * recordRepository.save() 以独立短事务落库。
 */
@Slf4j
@Service
public class AiConsultService {

    private final CircuitBreaker circuitBreaker;
    private final UserRepository userRepository;
    private final AiConversationRecordRepository recordRepository;
    private final AiChatContextBuilder contextBuilder;
    private final AiChatClientService aiChatClient;

    /** AI 长任务受管线程池（core 2 / max 8，用于 SSE 流式转发，替代原始 new Thread） */
    @Autowired
    @Qualifier("aiTaskExecutor")
    private ThreadPoolTaskExecutor aiTaskExecutor;

    /**
     * AI 服务出站统一客户端（A2）：内部令牌 + TraceId + SSE 连接构建。
     * 原 @Value internalToken 手工注入已移除 —— 与 RestTemplate 路径
     * （TracePropagationInterceptor）共用 AiInternalClient，杜绝双通路漂移。
     */
    @Autowired
    private AiInternalClient aiInternalClient;

    /**
     * 统一授权判定（docs/203）。
     *
     * <p>AI 咨询是"长任务"：从构建健康快照到 AI 返回可能耗时数十秒。如果代管
     * 关系在调用途中被撤销，任务结束时<b>不能再把结果写进被监护人账下</b>，
     * 因此落库前必须用本服务重新判一次——构造注入会破坏既有单测的构造签名，
     * 这里与 {@link #aiInternalClient} 一致用字段注入。</p>
     */
    @Autowired
    private SubjectAccessService subjectAccessService;


    /** 固定尾部温馨提示（后端拼接，不由 AI 生成） */
    private static final String FIXED_DISCLAIMER =
            "\n\n温馨提示：以上仅为营养参考方案，存在基础疾病请遵医嘱。";

    public AiConsultService(CircuitBreaker circuitBreaker,
                            UserRepository userRepository,
                            AiConversationRecordRepository recordRepository,
                            AiChatContextBuilder contextBuilder,
                            AiChatClientService aiChatClient) {
        this.circuitBreaker = circuitBreaker;
        this.userRepository = userRepository;
        this.recordRepository = recordRepository;
        this.contextBuilder = contextBuilder;
        this.aiChatClient = aiChatClient;
    }

    /**
     * AI 健康咨询（同步完整链路）。
     * @param highPerformance 高性能模式开关（true=云端直连快速生成，false=普通模式完整链路）
     */
    public Map<String, Object> consult(Integer userId, String question, boolean highPerformance) {
        return consult(userId, question, highPerformance, null, null);
    }

    public Map<String, Object> consult(Integer userId, String question, boolean highPerformance,
                                       String anonToken) {
        return consult(userId, question, highPerformance, anonToken, null);
    }

    /** 带匿名凭证与会话 id 的咨询（凭证与 id 都只透传，语义判断在 ai_service）。 */
    public Map<String, Object> consult(Integer userId, String question, boolean highPerformance,
                                       String anonToken, String conversationId) {
        return consult(userId, userId, question, highPerformance, anonToken, conversationId);
    }

    /**
     * 带操作者身份的咨询。
     *
     * @param actorId   发起本次请求的登录用户（代管场景下与 userId 不同）
     * @param userId    数据归属人（结果写入谁的健康记录）
     */
    public Map<String, Object> consult(Integer actorId, Integer userId, String question, boolean highPerformance,
                                       String anonToken, String conversationId) {
        log.info("开始AI健康咨询, userId={}, question={}", userId,
                question != null && question.length() > 50 ? question.substring(0, 50) + "..." : question);
        User user = userRepository.findById(userId).orElse(null);
        if (user == null) {
            throw new RuntimeException("用户不存在");
        }

        String today = LocalDate.now().format(DateTimeFormatter.ISO_LOCAL_DATE);

        // 1. 构建健康数据快照（含身体数据 + 运动数据 + 饮食数据）
        Map<String, Object> snapshot = contextBuilder.buildHealthSnapshot(user, today);
        String snapshotJson;
        try {
            snapshotJson = aiChatClient.getObjectMapper().writeValueAsString(snapshot);
        } catch (org.springframework.web.client.HttpClientErrorException e) {
            // 上游 4xx 原样上抛：由 Controller 转成同样的 HTTP 状态
            throw e;
        } catch (Exception e) {
            snapshotJson = "{}";
        }

        // 2. RAG 检索与系统提示词组装已收敛至 AI 服务内部（orchestrator 自行检索并组装），
        //    后端只负责组装健康快照并透传，避免两端各做一次检索造成阈值与上下文漂移。

        // 3. 调用 AI 服务（仅透传健康快照，AI 内部完成 RAG + 提示词组装）
        String reply = aiChatClient.callAiService(userId, question, snapshot, highPerformance,
                anonToken, conversationId);

        // 5. 后端拼接固定尾部温馨提示（不由 AI 生成）
        reply = reply + FIXED_DISCLAIMER;

        // 5.5 授权复查（docs/203）：任务执行期间关系可能已被撤销。
        //     落库前重新判定；不通过则整条结果丢弃，不写任何记录。
        SubjectAccessDecision access = subjectAccessService != null
                ? subjectAccessService.check(actorId, userId, AccessAction.WRITE)
                : SubjectAccessPolicy.decide(actorId, userId, AccessAction.WRITE, null);
        if (!access.isAllowed()) {
            log.warn("咨询任务执行期间授权失效，丢弃结果不落库: {}", access);
            throw new SubjectAccessDeniedException(access);
        }

        // 6. 保存记录
        AiConversationRecord record = new AiConversationRecord();
        record.setUserId(userId);
        record.setModel("AI_SERVICE");
        record.setQuestion(question);
        record.setReply(reply);
        record.setHealthSnapshotJson(snapshotJson);
        record = recordRepository.save(record);

        // 7. 返回结果
        Map<String, Object> result = new HashMap<>();
        // 会话 id 与匿名凭证必须回传：**不返回的话前端无法续写**，
        // 每次提问都会新建一个会话（历史面板永远只有一轮）
        Map<String, Object> full = aiChatClient.takeLastFullResult();
        if (full != null) {
            Object convId = full.get("conversation_id");
            if (convId == null && full.get("data") instanceof Map) {
                convId = ((Map<?, ?>) full.get("data")).get("conversation_id");
            }
            if (convId != null) {
                result.put("conversation_id", String.valueOf(convId));
            }
            Object anon = full.get("anon_token");
            if (anon == null && full.get("data") instanceof Map) {
                anon = ((Map<?, ?>) full.get("data")).get("anon_token");
            }
            if (anon != null) {
                result.put("anon_token", String.valueOf(anon));
            }
            // 执行状态（normal / rule_fallback）必须原样透传：
            // 前端要据此提示"本次为基础规则回答"，历史重新打开也要能看出来。
            // 契约来自 ai_service 的 `execution`，Java 不解释、不改写。
            Object exec = full.get("execution");
            if (exec == null && full.get("data") instanceof Map) {
                exec = ((Map<?, ?>) full.get("data")).get("execution");
            }
            if (exec != null) {
                result.put("execution", exec);
            }
            // 写回提议卡（F-6）：非流式接口与流式 done 事件必须同一契约。
            // 此前这里只回传 conversation_id/anon_token/execution，write_proposal
            // 留在 Python 响应里没有透出 —— 非流式调用方永远拿不到确认卡。
            Object proposal = full.get("write_proposal");
            Object taskCard = full.get("task_card");
            if (full.get("data") instanceof Map) {
                Map<?, ?> data = (Map<?, ?>) full.get("data");
                if (proposal == null) {
                    proposal = data.get("write_proposal");
                }
                if (taskCard == null) {
                    taskCard = data.get("task_card");
                }
            }
            if (proposal != null) {
                result.put("write_proposal", proposal);
            }
            if (taskCard != null) {
                result.put("task_card", taskCard);
            }
        }
        result.put("recordId", record.getId());
        result.put("reply", reply);
        result.put("forUserId", userId);
        result.put("forUsername", user.getUsername());
        result.put("snapshot", snapshot);
        // RAG 已收敛至 AI 服务内部执行，后端不再预检索；保留字段以兼容响应结构
        result.put("ragUsed", false);
        return result;
    }

    /**
     * 语音意图分析（P3-P3）：转写文本 → AI 服务本地 Ollama → 结构化意图。
     * 用长超时模板：本地模型冷加载可达分钟级；AI 服务侧自身 25s 超时后会降级透传。
     */
    public Map<String, Object> voiceIntent(String transcript) {
        if (circuitBreaker.isOpen()) {
            log.warn("AI服务熔断保护中，跳过语音意图分析");
            Map<String, Object> errorMap = new LinkedHashMap<>();
            errorMap.put("error", circuitBreaker.buildBreakerMessage());
            return errorMap;
        }
        Map<String, Object> requestBody = new LinkedHashMap<>();
        requestBody.put("transcript", transcript);
        return aiChatClient.postForMapLong("/voice/intent", requestBody, "语音意图分析");
    }

    /**
     * 流式 AI 咨询：构建健康快照后转发 AI 服务的 /chat/stream SSE 流。
     * 因 RestTemplate 不支持 SSE 流式响应，这里使用 HttpURLConnection 逐行读取并
     * 转发到 Spring SseEmitter（事件类型透传：thinking/delta/done/error）。
     * 使用受管线程池 aiTaskExecutor 执行，避免每次请求原始 new Thread 创建线程。
     * @param highPerformance 高性能模式开关（true=AI 服务走真流式云端生成，false=完整链路）
     */
    public void consultStream(SseEmitter emitter, Integer userId, String question, boolean highPerformance,
                              List<String> images) {
        consultStream(emitter, userId, question, highPerformance, images, null);
    }

    /**
     * 流式 AI 咨询（含语音能力提示）。
     * @param capabilityHint 语音预览承诺的能力（{@code {"capability":..., "slots":{...}}}），
     *                       仅作**提示**——ai_service 侧有规则闸门，冲突时服务端可否决。
     *                       null 表示本次不是语音确认发送（走普通能力判定）。
     */
    public void consultStream(SseEmitter emitter, Integer userId, String question, boolean highPerformance,
                              List<String> images, Map<String, Object> capabilityHint) {
        consultStream(emitter, userId, question, highPerformance, images, capabilityHint, null, null);
    }

    public void consultStream(SseEmitter emitter, Integer userId, String question, boolean highPerformance,
                              List<String> images, Map<String, Object> capabilityHint, String anonToken) {
        consultStream(emitter, userId, question, highPerformance, images, capabilityHint, anonToken, null);
    }

    /** 带匿名凭证与会话 id 的流式咨询。 */
    public void consultStream(SseEmitter emitter, Integer userId, String question, boolean highPerformance,
                              List<String> images, Map<String, Object> capabilityHint, String anonToken,
                              String conversationId) {
        try {
            aiTaskExecutor.execute(() -> {
            HttpURLConnection conn = null;
            // SSE 生命周期句柄：客户端断开或超时时，必须能主动掐断上游读取。
            // 此前完全没有注册 onTimeout/onError —— 客户端一断，转发线程仍阻塞在
            // readLine()，要等上游 300s 读超时才释放，线程池与上游连接同时泄漏。
            final AtomicReference<BufferedReader> readerRef = new AtomicReference<>();
            try {
                if (circuitBreaker.isOpen()) {
                    log.warn("AI服务熔断保护中，跳过流式咨询");
                    emitter.send(SseEmitter.event().name("error")
                            .data("{\"message\":\"" + aiChatClient.escapeJson(circuitBreaker.buildBreakerMessage()) + "\"}"));
                    emitter.complete();
                    return;
                }
                User user = userRepository.findById(userId).orElse(null);
                if (user == null) {
                    emitter.send(SseEmitter.event().name("error").data("{\"message\":\"用户不存在\"}"));
                    emitter.complete();
                    return;
                }
                String today = LocalDate.now().format(DateTimeFormatter.ISO_LOCAL_DATE);
                Map<String, Object> snapshot = contextBuilder.buildHealthSnapshot(user, today);

                // 构造 AI 服务请求体（与 /consult 保持一致，透传 health_snapshot）
                Map<String, Object> requestBody = new LinkedHashMap<>();
                requestBody.put("message", question);
                requestBody.put("user_id", userId);
                requestBody.put("health_snapshot", snapshot);
                requestBody.put("high_performance", highPerformance);
                // 会话 id 必须透传：不透传的话流式每次都新建会话 ——
                // 表现为"续写变成新开一段"、历史面板永远只有一轮，
                // 而且**越权流式续写也会成功**（它根本没碰别人的会话）
                if (conversationId != null && !conversationId.trim().isEmpty()) {
                    requestBody.put("conversation_id", conversationId.trim());
                }
                // P3-P3 多模态：图片 dataURL 列表透传到 AI 服务（AI 层走 deepseek-flash 识别）
                if (images != null && !images.isEmpty()) {
                    requestBody.put("images", images);
                }
                // P3-P3 语音贯通：语音预览承诺的能力提示（AI 层有否决权，不是硬指令）
                if (capabilityHint != null && !capabilityHint.isEmpty()) {
                    requestBody.put("capability_hint", capabilityHint);
                }

                // A2（2026-10-15）：连接构建 + 头部注入收敛到 AiInternalClient ——
                // 与 RestTemplate 路径（TracePropagationInterceptor）同一套逻辑。
                // 直连路径曾两个头都缺：ai_service 开启内部鉴权后流式咨询被 401
                // 拒绝（整条不通），且流式请求在 trace 链里是断点。
                String streamUrl = aiChatClient.getRestClientConfig().getAiBaseUrl() + "/chat/stream";
                conn = aiInternalClient.openStream(
                        streamUrl, aiChatClient.getObjectMapper().writeValueAsString(requestBody),
                        anonToken);

                // 拿到上游连接后立即绑定生命周期回调，确保任何退出路径都能掐断上游。
                // conn 在声明处被赋过 null（两次赋值）→ 不是 effectively final，
                // 无法被 lambda 捕获，故用 final 别名持有它。
                final HttpURLConnection upstream = conn;
                emitter.onTimeout(() -> abortUpstream(upstream, readerRef, "超时"));
                emitter.onError(e -> abortUpstream(upstream, readerRef, "异常(" + e.getMessage() + ")"));

                int code = conn.getResponseCode();
                if (code != 200) {
                    circuitBreaker.recordFailure();
                    String errBody = "";
                    if (conn.getErrorStream() != null) {
                        errBody = new String(aiChatClient.readAll(conn.getErrorStream()), StandardCharsets.UTF_8);
                    }
                    emitter.send(SseEmitter.event().name("error")
                            .data("{\"message\":\"AI 服务返回异常(" + code + "): " + aiChatClient.escapeJson(errBody) + "\"}"));
                    emitter.complete();
                    return;
                }

                // 逐行读取 SSE 事件并转发（event: xxx / data: {json} / : 心跳注释）
                try (BufferedReader reader = new BufferedReader(
                        new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8))) {
                    readerRef.set(reader);
                    String eventType = null;
                    StringBuilder dataBuf = new StringBuilder();
                    String line;
                    while ((line = reader.readLine()) != null) {
                        if (line.isEmpty()) {
                            // 事件块结束。SSE 规范：无 event: 时默认事件名为 "message"，
                            // 不能因为 eventType==null 就丢弃整条（会静默丢数据）。
                            if (dataBuf.length() > 0) {
                                String name = (eventType == null || eventType.isEmpty())
                                        ? "message" : eventType;
                                String payloadStr = "done".equals(name)
                                        ? stripStreamAdminMeta(dataBuf.toString()) : dataBuf.toString();
                                emitter.send(SseEmitter.event().name(name).data(payloadStr));
                            }
                            eventType = null;
                            dataBuf = new StringBuilder();
                            continue;
                        }
                        if (line.startsWith(":")) {
                            // 心跳注释行（keep-alive）：透传原样，保浏览器连接不被中间层掐断。
                            emitter.send(SseEmitter.event().comment(line.substring(1)));
                        } else if (line.startsWith("event:")) {
                            eventType = line.substring(6).trim();
                        } else if (line.startsWith("data:")) {
                            // 多行 data 按 SSE 规范用 \n 连接，且保留首字符空格（data: 后应保留一个空格）。
                            if (dataBuf.length() > 0) {
                                dataBuf.append('\n');
                            }
                            dataBuf.append(line.length() > 5 && line.charAt(5) == ' '
                                    ? line.substring(6) : line.substring(5));
                        }
                    }
                    // 兜底：最后一条未以空行结束的事件
                    if (dataBuf.length() > 0) {
                        String name = (eventType == null || eventType.isEmpty())
                                ? "message" : eventType;
                        String payloadStr = "done".equals(name)
                                ? stripStreamAdminMeta(dataBuf.toString()) : dataBuf.toString();
                        emitter.send(SseEmitter.event().name(name).data(payloadStr));
                    }
                }
                circuitBreaker.recordSuccess();
                emitter.complete();
            } catch (Exception e) {
                circuitBreaker.recordFailure();
                log.error("SSE 流式咨询转发失败: {}", e.getMessage(), e);
                try {
                    emitter.send(SseEmitter.event().name("error")
                            .data("{\"message\":\"流式咨询失败: " + aiChatClient.escapeJson(String.valueOf(e.getMessage())) + "\"}"));
                } catch (Exception ignore) {
                    // emitter 已断开，忽略
                }
                emitter.complete();
            } finally {
                readerRef.set(null);
                if (conn != null) conn.disconnect();
            }
            });
        } catch (RejectedExecutionException e) {
            // 线程池已满且不再退回调用线程执行（docs/14 CallerRunsPolicy 缺口）：
            // 就地回 SSE error 事件并结束，避免 Tomcat 请求线程被长流占用。
            log.warn("AI 流式咨询线程池已满，拒绝本次请求");
            try {
                emitter.send(SseEmitter.event().name("error")
                        .data("{\"message\":\"当前咨询人数较多，请稍后重试\",\"errorCode\":\"AI_BUSY\"}"));
            } catch (Exception ignore) {
                // emitter 已断开，忽略
            }
            emitter.complete();
        }
    }

    /**
     * 客户端断开/超时时掐断上游：关闭读取流会让阻塞中的 {@code readLine()}
     * 立即抛 IOException，转发线程得以退出；再 {@code disconnect()} 释放上游连接。
     *
     * 缺少这一步时，一个断开的客户端会一直占住受管线程池（max 8）的一个线程
     * 和一条上游连接，直到上游读超时 —— 并发下很快耗尽线程池。
     */
    private void abortUpstream(HttpURLConnection conn,
                               AtomicReference<BufferedReader> readerRef,
                               String reason) {
        log.warn("SSE 客户端{}，主动断开上游连接", reason);
        BufferedReader reader = readerRef.get();
        if (reader != null) {
            try {
                reader.close();
            } catch (Exception ignore) {
                // 关闭失败无需处理，disconnect 会兜底
            }
        }
        try {
            conn.disconnect();
        } catch (Exception ignore) {
            // 已断开，忽略
        }
    }

    /**
     * 剥离 SSE done 事件中的管理员端元数据（耗时明细 / 路由 / 模式 / 校验 / 检索明细 / token），
     * 普通用户只保留对话所需的业务字段（conversation_id / response / snapshot 等）。
     *
     * <p>``retrieve_info`` 是唯一的例外：它**不直接透传**，而是降级重写成
     * ``citations``（来源 / 分类 / 摘要 / 相似度）。原因：原始结构里带整段知识库
     * 正文与内部字段，直接给前端既冗长又有暴露风险；而「这条回答依据什么」是
     * 用户可见的产品能力，不能一删了之（删掉后前端依据面板只能是空的）。
     */
    // 包级可见（非 private）：同包的单元测试要直接钉住"黑名单剥离"的
    // 双向契约 —— 已知管理字段必须剥除，**未知字段必须透传**（C3）。
    // 任务卡/快照/视觉信息都是靠这条"未知即透传"传到前端的，
    // 改成白名单会静默吞掉它们（历史上因此丢过字段）。
    String stripStreamAdminMeta(String dataJson) {
        if (dataJson == null || dataJson.isEmpty()) return dataJson;
        try {
            Map<String, Object> data = aiChatClient.getObjectMapper().readValue(dataJson, Map.class);
            if (data == null) return dataJson;
            data.remove("timing_breakdown");
            data.remove("elapsed_seconds");
            data.remove("route");
            data.remove("mode");
            data.remove("provider");
            Object rawRetrieve = data.remove("retrieve_info");
            data.remove("validation");
            data.remove("_meta");
            data.remove("tokens");
            List<Map<String, Object>> citations = toCitations(rawRetrieve);
            if (!citations.isEmpty()) {
                data.put("citations", citations);
            }
            return aiChatClient.getObjectMapper().writeValueAsString(data);
        } catch (Exception e) {
            log.warn("剥离 done 事件元数据失败，原样转发: {}", e.getMessage());
            return dataJson;
        }
    }

    /** 把 AI 侧的 retrieve_info 转成用户可见的「依据」：来源 / 分类 / 摘要 / 相似度。 */
    private List<Map<String, Object>> toCitations(Object raw) {
        List<Map<String, Object>> out = new ArrayList<>();
        if (!(raw instanceof List)) return out;
        for (Object item : (List<?>) raw) {
            if (!(item instanceof Map)) continue;
            Map<?, ?> m = (Map<?, ?>) item;
            Map<String, Object> c = new LinkedHashMap<>();
            c.put("source", m.get("source") == null ? "" : String.valueOf(m.get("source")));
            c.put("category", m.get("category") == null ? "" : String.valueOf(m.get("category")));
            String snippet = m.get("content") == null ? "" : String.valueOf(m.get("content"));
            if (snippet.length() > 160) {
                snippet = snippet.substring(0, 160) + "…";
            }
            c.put("snippet", snippet);
            Object scoreKind = m.get("score_kind");
            c.put("score_kind", scoreKind == null ? "similarity" : String.valueOf(scoreKind));
            c.put("score", m.get("similarity"));
            out.add(c);
        }
        return out;
    }
}
