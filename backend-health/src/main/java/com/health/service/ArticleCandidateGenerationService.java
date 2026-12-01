package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.entity.Article;
import com.health.entity.ArticleCandidate;
import com.health.entity.ArticleGenerationArtifact;
import com.health.entity.Food;
import com.health.repository.ArticleRepository;
import com.health.repository.FoodRepository;
import com.health.util.BusinessException;
import com.health.util.ContentHash;
import com.health.util.ErrorCode;
import com.health.util.FoodBasisGate;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.web.server.ResponseStatusException;
import java.util.*;

/**
 * 单篇文章的模型请求：冻结基线 → 校验选中食材 → 生成 → <b>先存产物</b> → 再存候选。
 *
 * <p>顺序是这里最关键的东西（docs/141）。改造前是「生成 → 直接存候选」，
 * 候选保存失败时模型产物只存在于方法栈上，重试就要再跑一次模型。
 * 现在产物先独立落库，失败重试用同一个 {@code generationId} 就能跳过模型调用。</p>
 */
@Service
public class ArticleCandidateGenerationService {
    private static final Logger log = LoggerFactory.getLogger(ArticleCandidateGenerationService.class);

    private final ArticleRepository articles;
    private final FoodRepository foods;
    private final AiChatClientService ai;
    private final ArticleCandidateService candidates;
    private final ArticleGenerationArtifactService artifacts;
    private final ObjectMapper mapper;

    public ArticleCandidateGenerationService(ArticleRepository articles, FoodRepository foods,
            AiChatClientService ai, ArticleCandidateService candidates,
            ArticleGenerationArtifactService artifacts, ObjectMapper mapper) {
        this.articles = articles;
        this.foods = foods;
        this.ai = ai;
        this.candidates = candidates;
        this.artifacts = artifacts;
        this.mapper = mapper;
    }

    public ArticleCandidate generate(Integer articleId, Object rawFoodIds) {
        return generate(articleId, rawFoodIds, null);
    }

    /**
     * 生成候选。
     *
     * @param requestedGenerationId 非空表示<b>重试已有任务</b>：复用已保存的产物，
     *                              不重新调用模型；为空表示新任务。
     */
    public ArticleCandidate generate(Integer articleId, Object rawFoodIds, String requestedGenerationId) {
        List<Integer> foodIds = parseFoodIds(rawFoodIds);
        Article source = articles.findById(articleId).orElseThrow(() ->
                new ResponseStatusException(HttpStatus.NOT_FOUND, "文章不存在"));
        // Copy before HTTP: review must compare against the actual pre-generation baseline.
        Article baseline = mapper.convertValue(source, Article.class);
        if (!Arrays.asList("short", "medium", "long").contains(baseline.getLengthType()))
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "未知篇幅类型");
        String topic = baseline.getTopic();
        if (topic == null || topic.trim().isEmpty()) topic = baseline.getTitle();
        if (topic == null || topic.trim().isEmpty())
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "文章缺少主题和标题");
        for (Integer foodId : foodIds) {
            Food food = foods.findById(foodId).orElseThrow(() ->
                    new ResponseStatusException(HttpStatus.BAD_REQUEST, "选中的食物不存在或尚未公开"));
            if (!"approved".equals(food.getStatus()))
                throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "选中的食物不存在或尚未公开");
            // 用途门禁（docs/341）：必须在调模型之前拦，且只有 confirmed 放行。
            // 这里是拦「单行图」唯一可靠的位置 —— AI 侧的图表核对对少于 2 行的图整块跳过。
            requireUsableBasisStatus(food);
        }

        String requestHash = artifacts.requestHash(topic.trim(), baseline.getAudience(),
                baseline.getLengthType(), foodIds);

        // 任务 ID 由调用方给（幂等键语义）或服务端生成。
        // 调用方给的好处：请求失败时它**已经知道**该用哪个 id 重试，
        // 不用依赖错误响应把 id 带回来。
        String generationId = requestedGenerationId == null ? null : requestedGenerationId.trim();
        if (generationId == null || generationId.isEmpty()) {
            generationId = ArticleGenerationArtifactService.newGenerationId();
        } else {
            ArticleGenerationArtifact existing = artifacts.find(generationId);
            if (existing != null) return resume(baseline, topic.trim(), existing, requestHash, foodIds);
            // 产物不存在有两种可能：① 上一次在调模型阶段就失败了（没有产物可复用，
            // 重新生成是唯一选择）；② 保存成功但响应丢失（候选其实已存在）。
            // ②用候选去重兜住，见 stageSnapshot 的幂等分支。
            log.info("generationId={} 无产物记录，按新任务处理", generationId);
        }
        // 关键顺序（docs/215 补口）：**先登记意图，再调模型**。
        // 否则请求在网络上丢失时，Java 进程里没有任何这次调用的痕迹，
        // 后台补偿既不知道 generationId，也无法判断"到底执行没执行"。
        ArticleGenerationArtifact intent = beginIntent(generationId, baseline, requestHash, foodIds);
        if (intent != null
                && !ArticleGenerationArtifactService.STATUS_GENERATING.equals(intent.getStatus())) {
            // 并发提交时另一个线程已经登记并推进了状态 → 按已有任务处理
            return resume(baseline, topic.trim(), intent, requestHash, foodIds);
        }
        return startNew(baseline, topic.trim(), requestHash, foodIds, generationId);
    }

    /** 登记意图；唯一键竞争时读回对方那一行（并发同 ID 提交只跑一份）。 */
    private ArticleGenerationArtifact beginIntent(String generationId, Article baseline,
                                                  String requestHash, List<Integer> foodIds) {
        try {
            return artifacts.begin(generationId, baseline, requestHash, foodIds);
        } catch (DataIntegrityViolationException race) {
            ArticleGenerationArtifact existing = artifacts.find(generationId);
            if (existing != null) return existing;
            throw race;
        }
    }

    // ---------------- 新任务 ----------------

    private ArticleCandidate startNew(Article baseline, String topic, String requestHash,
                                      List<Integer> foodIds, String generationId) {
        // generationId 就是 AI 侧长任务 task_id：并发提交只跑一份、超时后可按它查状态、
        // 重试用同一 id 会直接回放已完成结果而不重新调用模型（docs/215）。
        Map<String, Object> payload = requestPayload(topic, baseline, foodIds, generationId);
        // 产物先落库（独立事务提交）。顺序不能反：先存候选的话，
        // 候选保存失败时产物还没落盘，就退回到"重试必重新生成"。
        ArticleGenerationArtifact saved =
                artifacts.savePayload(generationId, baseline, requestHash, foodIds, payload);
        return stageAndRecord(saved, baseline, payload, generationId);
    }

    /**
     * 调模型并区分"确定失败"与"结果未知"。
     *
     * <ul>
     *   <li>读超时 / 熔断 / 网络包装异常：AI 侧可能仍在跑 → <b>保留 generating</b>，
     *       交给同一 generationId 的重试或后台补偿去确认，不能当失败处理；</li>
     *   <li>AI 明确返回失败/取消/中断：落终态，避免补偿反复重试；</li>
     *   <li>载荷不合法（缺数据集/空正文）：确定失败，同样落终态。</li>
     * </ul>
     */
    private Map<String, Object> requestPayload(String topic, Article baseline, List<Integer> foodIds,
                                               String generationId) {
        try {
            Map<String, Object> payload = ai.generateArticleMotherDraftPayload(
                    topic, baseline.getAudience(), null, foodIds, generationId, baseline.getId());
            if (payload == null)
                throw new ResponseStatusException(HttpStatus.BAD_GATEWAY, "AI服务未返回母稿载荷");
            if (!foodIds.isEmpty()) requireSelectedDataset(payload, foodIds);
            return payload;
        } catch (RuntimeException e) {
            if (isIndeterminateOutcome(e)) {
                log.warn("生成结果未知，保留任务待恢复 generationId={}: {}", generationId, e.getMessage());
            } else {
                String code = errorCodeOf(e);
                String status = ErrorCode.GENERATION_CANCELLED.equals(code)
                        ? ArticleGenerationArtifactService.STATUS_GENERATION_CANCELLED
                        : ArticleGenerationArtifactService.STATUS_GENERATION_FAILED;
                artifacts.markGenerationTerminal(generationId, status, code + ": " + e.getMessage());
            }
            throw e;
        }
    }

    private static boolean isIndeterminateOutcome(RuntimeException e) {
        if (e instanceof AiServiceUnavailableException) return true;
        if (e instanceof BusinessException) {
            String code = ((BusinessException) e).getErrorCode();
            return ErrorCode.GENERATION_TIMEOUT.equals(code)
                    || ErrorCode.GENERATION_IN_PROGRESS.equals(code);
        }
        if (e instanceof ResponseStatusException) return false; // 我们自己判定的确定性失败
        return true; // 熔断 / 序列化 / 其它网络包装：无法确认 AI 侧是否执行
    }

    private static String errorCodeOf(RuntimeException e) {
        return e instanceof BusinessException
                ? ((BusinessException) e).getErrorCode()
                : e.getClass().getSimpleName();
    }

    // ---------------- 长任务：查询 / 取消（docs/215） ----------------

    /**
     * 查询一条生成任务的真实状态。
     *
     * <p>本地已记录的失败或取消直接返回。其他任务查询 AI 侧状态；
     * 本地有产物时一并返回，帮助区分候选已保存和等待保存。</p>
     *
     * <p>AI 不可达时 **不猜**：返回 status=unknown + GENERATION_STATUS_UNKNOWN，
     * 前端应提示"暂时查不到状态"，而不是当成失败重新生成。</p>
     */
    public Map<String, Object> generationStatus(Integer articleId, String generationId) {
        String taskId = requireGenerationId(generationId);
        Map<String, Object> view = new LinkedHashMap<>();
        view.put("generationId", taskId);
        view.put("articleId", articleId);
        ArticleGenerationArtifact artifact = artifacts.find(taskId);
        if (artifact != null) {
            if (!Objects.equals(artifact.getArticleId(), articleId)) {
                throw new BusinessException(HttpStatus.CONFLICT, ErrorCode.GENERATION_CONFLICT,
                        "该 generationId 属于另一篇文章");
            }
            view.put("localArtifactStatus", artifact.getStatus());
            view.put("candidateId", artifact.getCandidateId());
            view.put("traceId", artifact.getTraceId());
            view.put("localCompleted",
                    ArticleGenerationArtifactService.STATUS_CANDIDATE_SAVED.equals(artifact.getStatus()));
            BusinessException terminal = terminalFailure(artifact);
            if (terminal != null) {
                return terminalStatus(view, artifact, terminal);
            }
        } else {
            view.put("localArtifactStatus", null);
            view.put("localCompleted", false);
        }
        try {
            Map<String, Object> aiStatus = ai.fetchGenerationTaskStatus(taskId, articleId);
            view.putAll(aiStatus);
        } catch (BusinessException e) {
            view.put("status", "unknown");
            view.put("errorCode", e.getErrorCode());
            view.put("message", e.getReason());
            view.put("action", "RESTORE_OBSERVABILITY");
            view.put("retryable", false);
        }
        return view;
    }

    /**
     * 取消一条生成任务。
     *
     * <p>取消成功后 AI 不可能再返回结果，因此不会有产物/候选写回。
     * 候选已经保存（任务已完成）时拒绝取消 —— 不能把已完成的东西说成"已取消"。</p>
     */
    public Map<String, Object> cancelGeneration(Integer articleId, String generationId) {
        String taskId = requireGenerationId(generationId);
        Map<String, Object> view = new LinkedHashMap<>();
        view.put("generationId", taskId);
        ArticleGenerationArtifact artifact = artifacts.find(taskId);
        if (artifact != null) {
            if (!Objects.equals(artifact.getArticleId(), articleId)) {
                throw new BusinessException(HttpStatus.CONFLICT, ErrorCode.GENERATION_CONFLICT,
                        "该 generationId 属于另一篇文章");
            }
            if (ArticleGenerationArtifactService.STATUS_CANDIDATE_SAVED.equals(artifact.getStatus())) {
                throw new BusinessException(HttpStatus.CONFLICT,
                        ErrorCode.GENERATION_ALREADY_COMPLETED,
                        "该任务已生成并保存候选，无法取消");
            }
            BusinessException terminal = terminalFailure(artifact);
            if (terminal != null) {
                return terminalStatus(view, artifact, terminal);
            }
        }
        Map<String, Object> aiView = ai.cancelGenerationTask(taskId, articleId);
        view.putAll(aiView);
        // 取消已生效：立刻把待恢复的意图落终态。
        // 否则补偿任务在保留期内还会去 AI 查一次，甚至可能把"取消后迟到"的结果拉回来。
        if (artifact != null && "cancelled".equals(String.valueOf(aiView.get("status")))) {
            artifacts.markGenerationTerminal(taskId,
                    ArticleGenerationArtifactService.STATUS_GENERATION_CANCELLED, "用户取消");
            if (artifact.getStatus() == null
                    || ArticleGenerationArtifactService.STATUS_GENERATING.equals(artifact.getStatus())) {
                view.put("localArtifactStatus",
                        ArticleGenerationArtifactService.STATUS_GENERATION_CANCELLED);
            }
        } else if (artifact != null) {
            view.put("localArtifactStatus", artifact.getStatus());
        }
        return view;
    }

    private static Map<String, Object> terminalStatus(Map<String, Object> view,
                                                       ArticleGenerationArtifact artifact,
                                                       BusinessException terminal) {
        boolean cancelled = ErrorCode.GENERATION_CANCELLED.equals(terminal.getErrorCode());
        view.put("localArtifactStatus", artifact.getStatus());
        view.put("status", cancelled ? "cancelled" : "failed");
        view.put("errorCode", terminal.getErrorCode());
        view.put("message", terminal.getReason());
        view.put("action", "RETRY_NEW_TASK");
        view.put("retryable", false);
        return view;
    }

    private static BusinessException terminalFailure(ArticleGenerationArtifact artifact) {
        String generationId = artifact.getGenerationId();
        if (ArticleGenerationArtifactService.STATUS_GENERATION_CANCELLED.equals(artifact.getStatus())) {
            return BusinessException.generationCancelled(generationId);
        }
        if (!ArticleGenerationArtifactService.STATUS_GENERATION_FAILED.equals(artifact.getStatus())) {
            return null;
        }
        // 历史记录允许自由文本；只恢复明确登记的原因码，错误详情留在后台。
        String lastError = artifact.getLastError();
        String code = lastError == null ? "" : lastError.split(":", 2)[0].trim();
        switch (code) {
            case ErrorCode.ARTICLE_AUDIENCE_CONFLICT:
                return BusinessException.articleAudienceConflict("请核对原文的题目和目标人群，再发起候选生成");
            case ErrorCode.ARTICLE_AUDIENCE_UNCLEAR:
                return BusinessException.articleAudienceUnclear("请明确原文的目标人群，再发起候选生成");
            case ErrorCode.ARTICLE_AUDIENCE_NOT_DECLARED:
                return BusinessException.articleAudienceNotDeclared("请为原文设置目标人群，再发起候选生成");
            case ErrorCode.GENERATION_INTERRUPTED:
            case "INTERRUPTED":
                return BusinessException.generationInterrupted(generationId);
            default:
                return BusinessException.generationFailed(generationId, "上次生成已失败，请发起新任务");
        }
    }

    private static String requireGenerationId(String generationId) {
        if (generationId == null || generationId.trim().isEmpty()) {
            throw new BusinessException(HttpStatus.BAD_REQUEST,
                    ErrorCode.GENERATION_NOT_FOUND, "generationId 不能为空");
        }
        return generationId.trim();
    }

    // ---------------- 重试已有任务 ----------------

    private ArticleCandidate resume(Article baseline, String topic, ArticleGenerationArtifact artifact,
                                    String requestHash, List<Integer> foodIds) {
        String generationId = artifact.getGenerationId();

        // ① 归属：这个任务是不是这篇文章的
        if (!Objects.equals(artifact.getArticleId(), baseline.getId())) {
            throw new BusinessException(HttpStatus.CONFLICT, ErrorCode.GENERATION_CONFLICT,
                    "该 generationId 属于另一篇文章，不能复用");
        }
        // ② 原稿版本：生成之后原稿改过，旧产物就不能套到新版本上。
        //    **不能静默套用** —— 用户会以为拿到的是按新版原稿生成的内容。
        int currentRevision = baseline.getContentRevision() == null ? 0 : baseline.getContentRevision();
        int baseRevision = artifact.getBaseArticleRevision() == null ? -1 : artifact.getBaseArticleRevision();
        String currentHash = ContentHash.of(baseline);
        if (currentRevision != baseRevision
                || (artifact.getBaseArticleHash() != null
                    && !artifact.getBaseArticleHash().equals(currentHash))) {
            throw BusinessException.articleChanged(
                    "原稿在生成后已变更（revision " + baseRevision + " → " + currentRevision
                            + "），不能把旧产物套到新版本；请重新发起生成");
        }
        // ③ 输入：同一任务换了输入（主题/受众/篇幅/食物/配置版本）
        if (artifact.getRequestHash() != null && !artifact.getRequestHash().equals(requestHash)) {
            throw new BusinessException(HttpStatus.CONFLICT, ErrorCode.GENERATION_CONFLICT,
                    "同一 generationId 的生成输入已变化（主题/受众/篇幅/食物/配置），请新建生成任务");
        }
        BusinessException terminal = terminalFailure(artifact);
        if (terminal != null) {
            throw terminal;
        }
        // ④ 已经有候选：直接返回，不重复插入（覆盖"保存成功但响应丢失"）
        if (ArticleGenerationArtifactService.STATUS_CANDIDATE_SAVED.equals(artifact.getStatus())
                && artifact.getCandidateId() != null) {
            ArticleCandidate existing = candidates.findByGenerationId(generationId);
            if (existing != null) {
                log.info("重试命中已保存的候选 generationId={} candidateId={}", generationId, existing.getId());
                return existing;
            }
        }
        // ⑤ 已登记但模型结果还没回来（读超时 / 响应丢失）：
        //    用同一个 generationId 再要一次。AI 侧已完成 → 直接回放结果，
        //    不会重新消耗模型预算；仍在跑 → 409/504，由上层映射为处理中/超时。
        if (ArticleGenerationArtifactService.STATUS_GENERATING.equals(artifact.getStatus())) {
            Map<String, Object> replayed = requestPayload(topic, baseline, foodIds, generationId);
            ArticleGenerationArtifact saved =
                    artifacts.savePayload(generationId, baseline, requestHash, foodIds, replayed);
            return stageAndRecord(saved, baseline, replayed, generationId);
        }
        // ⑥ 读回产物。缺失/损坏 → 明确失败，**不自动重新生成**。
        Map<String, Object> payload = artifacts.loadPayload(artifact);
        if (!foodIds.isEmpty()) requireSelectedDataset(payload, foodIds);
        return stageAndRecord(artifact, baseline, payload, generationId);
    }

    // ---------------- 保存候选 + 记录结果 ----------------

    private ArticleCandidate stageAndRecord(ArticleGenerationArtifact artifact, Article baseline,
                                            Map<String, Object> payload, String generationId) {
        try {
            ArticleCandidate saved = candidates.stageSnapshot(baseline, payload, generationId);
            artifacts.markCandidateSaved(artifact, saved.getId());
            return saved;
        } catch (BusinessException e) {
            // 产物保留，只标记失败。重试时 status != candidate_saved，会走 loadPayload 再存一次。
            artifacts.markCandidateFailed(artifact, e.getErrorCode() + ": " + e.getReason());
            throw e;
        } catch (ResponseStatusException e) {
            // 载荷本身不合法（母稿为空/拆分失败）——4xx 原样抛，但同样记下来。
            artifacts.markCandidateFailed(artifact, "HTTP " + e.getStatus().value() + ": " + e.getReason());
            throw e;
        } catch (RuntimeException e) {
            // 未预期异常一律按服务端失败处理：**不能**让它冒到兜底 handler 变成 400，
            // 否则"服务端存不下"会被记成"调用方传错了"。
            log.error("候选保存失败 generationId={}", generationId, e);
            artifacts.markCandidateFailed(artifact, e.getClass().getSimpleName() + ": " + e.getMessage());
            // 对外只给：错误码 + 任务ID。**不带磁盘路径、不带异常类名、不带 SQL**。
            throw BusinessException.candidateSaveFailed(generationId,
                    "候选保存失败，生成产物已保留；可用同一 generationId 重试（不会重新调用模型）");
        }
    }

    // ---------------- 校验 ----------------

    /**
     * 口径审核状态门禁（docs/340 §4.2、docs/341、docs/350）。
     *
     * <p>只放行 {@link FoodBasisGate#CONFIRMED}，其余一律拒绝 —— 包括"未知取值"：
     * 判不了就不放行，不静默降级成"当作已批准"。</p>
     *
     * <p>判据本身在 {@link FoodBasisGate} 里，发布侧（{@code ArticleCandidateService#publish}）
     * 复用同一份，避免"生成拦住、发布放行"的判据漂移。这里只负责措辞与 HTTP 状态。</p>
     */
    private static void requireUsableBasisStatus(Food food) {
        FoodBasisGate.Rejection rejection = FoodBasisGate.reject(food.getBasisReviewStatus());
        if (rejection == null) return;
        throw new BusinessException(HttpStatus.BAD_REQUEST, rejection.getErrorCode(),
                "食物：" + food.getFoodId() + " " + rejection.getDetail() + "，不能生成数值图表");
    }

    static List<Integer> parseFoodIds(Object raw) {
        if (raw == null) return Collections.emptyList();
        if (!(raw instanceof List) || ((List<?>) raw).size() > 12)
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "食物ID须为最多12个正整数");
        Set<Integer> ids = new LinkedHashSet<>();
        for (Object value : (List<?>) raw) {
            // Jackson integers fit the database ID type; decimal/string/boolean coercion is forbidden.
            if (!(value instanceof Integer) || ((Integer) value) <= 0)
                throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "食物ID须为最多12个正整数");
            ids.add((Integer) value);
        }
        return new ArrayList<>(ids);
    }

    private void requireSelectedDataset(Map<String, Object> payload, List<Integer> foodIds) {
        Object raw = payload.get("food_dataset");
        if (!(raw instanceof Map)) throw datasetUnavailable();
        Map<?, ?> dataset = (Map<?, ?>) raw;
        Object version = dataset.get("dataset_id"), rows = dataset.get("rows");
        if (!(version instanceof String) || !((String) version).startsWith("food-dataset:")
                || !"每100克可食部".equals(dataset.get("basis")) || !(rows instanceof List))
            throw datasetUnavailable();
        Set<Integer> actual = new LinkedHashSet<>();
        for (Object row : (List<?>) rows) {
            if (!(row instanceof Map)) throw datasetUnavailable();
            Object id = ((Map<?, ?>) row).get("food_id");
            if (!(id instanceof Integer) || !actual.add((Integer) id)) throw datasetUnavailable();
        }
        if (!actual.equals(new HashSet<>(foodIds))) throw datasetUnavailable();
    }

    private ResponseStatusException datasetUnavailable() {
        return new ResponseStatusException(HttpStatus.BAD_GATEWAY, "AI服务未返回选定食物的数据集，请确认已部署新版AI服务");
    }
}
