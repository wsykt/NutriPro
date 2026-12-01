package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.entity.Article;
import com.health.entity.ArticleCandidate;
import com.health.entity.ArticlePublication;
import com.health.entity.ArticleReviewLedger;
import com.health.repository.ArticleRepository;
import com.health.repository.ArticleCandidateRepository;
import com.health.repository.ArticlePublicationRepository;
import com.health.repository.ArticleReviewLedgerRepository;
import com.health.util.ArticlePublishGate;
import com.health.util.ArticleSplitUtil;
import com.health.util.ArticleSnapshot;
import com.health.util.BusinessException;
import com.health.util.ContentHash;
import com.health.util.ErrorCode;
import com.health.util.FoodBasisGate;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.BeanUtils;
import org.springframework.stereotype.Service;
import org.springframework.web.server.ResponseStatusException;
import org.springframework.http.HttpStatus;
import org.springframework.transaction.annotation.Transactional;
import java.time.LocalDate;
import java.util.*;

/** Stages a single length variant without updating any published article. */
@Service
public class ArticleCandidateService {
    private static final Logger log = LoggerFactory.getLogger(ArticleCandidateService.class);

    /**
     * 文章被撤回（下线）后的状态。
     *
     * 公开读取路径一律只认 published，所以落成这个状态就等于"全面下线"：
     * 列表、分类、话题、搜索、相关推荐、按 ID 详情都看不到（管理端 includeUnpublished 仍可预览）。
     */
    public static final String STATUS_WITHDRAWN = "withdrawn";

    private final ArticleRepository articles;
    private final ArticleCandidateRepository candidates;
    private final ArticlePublicationRepository publications;
    private final ArticleReviewLedgerRepository ledger;
    private final FoodSourceGuard foodGate;
    private final ObjectMapper mapper;
    private final TestFaultSwitch faultSwitch;

    public ArticleCandidateService(ArticleRepository articles, ArticleCandidateRepository candidates,
                                   ArticlePublicationRepository publications,
                                   ArticleReviewLedgerRepository ledger,
                                   FoodSourceGuard foodGate,
                                   ObjectMapper mapper,
                                   TestFaultSwitch faultSwitch) {
        this.articles = articles;
        this.candidates = candidates;
        this.publications = publications;
        this.ledger = ledger;
        this.foodGate = foodGate;
        this.mapper = mapper;
        this.faultSwitch = faultSwitch;
    }

    public List<ArticleCandidate> list(Integer articleId) {
        return candidates.findByArticleIdOrderByCreatedAtDesc(articleId);
    }

    /** 按生成任务查候选（重试去重用）。没有就返回 null。 */
    public ArticleCandidate findByGenerationId(String generationId) {
        if (generationId == null || generationId.trim().isEmpty()) return null;
        return candidates.findFirstByGenerationId(generationId.trim()).orElse(null);
    }

    /** Review is a separate state transition, never a publication action. */
    @Transactional
    public ArticleCandidate review(Integer articleId, Integer candidateId, Long expectedVersion,
                                   boolean accept, String note, String reviewer) {
        if (note == null || note.trim().isEmpty() || note.length() > 2000)
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "请填写不超过2000字的审核意见");
        ArticleCandidate row = candidates.findById(candidateId).orElseThrow(() ->
                BusinessException.notFound("候选稿不存在"));
        if (!Objects.equals(articleId, row.getArticleId()))
            throw BusinessException.notFound("候选稿不属于该文章");
        if (!"pending_review".equals(row.getStatus()) || expectedVersion == null || !expectedVersion.equals(row.getVersion()))
            throw new ResponseStatusException(HttpStatus.CONFLICT, "候选稿已审核或版本已变化，请刷新");
        if (reviewer == null || reviewer.trim().isEmpty())
            throw new ResponseStatusException(HttpStatus.UNAUTHORIZED, "缺少审核身份");
        // 逐段条目存在时，"整篇通过"不再足够：必须逐条给出接受/退回，
        // 否则无法回答"这句话是谁确认的"。没有条目的历史候选仍走整篇意见。
        List<Map<String, Object>> requiredItems = claimReviewItems(row);
        if (accept && !requiredItems.isEmpty()) {
            throw new ResponseStatusException(HttpStatus.CONFLICT,
                    "该候选含 " + requiredItems.size() + " 条逐段论断条目，请逐条确认后再通过");
        }
        if (accept) {
            // 准入口径（S2.1 C 块，按 T1 收口）：**只认 technicalStatus，不再回退旧 gateStatus**。
            //
            // 之前这里保留了一条兼容分支：新字段为空时解析 reportJson 的 gateStatus 判断。
            // 那等于同时存在两套权限推导 —— 同一份数据可能因为走哪条分支得出不同结论，
            // 且旧口径要求 gateStatus == published，会让低分稿子永远过不了审。
            // T1 明确要求「旧 gateStatus 只作历史展示」，所以分支已删除。
            //
            // 新口径：只有 passed 能过。failed / error / not_run / 未知值 / 空值一律拒绝，
            // 每种给不同提示，让审核人知道该做什么。
            String tech = row.getTechnicalStatus();
            if (!ArticlePublishGate.TECH_PASSED.equals(tech)) {
                if (ArticlePublishGate.TECH_FAILED.equals(tech)) {
                    throw new ResponseStatusException(HttpStatus.CONFLICT,
                            "技术检查未通过（存在阻断性问题），请先修改内容");
                }
                if (ArticlePublishGate.TECH_ERROR.equals(tech)) {
                    throw new ResponseStatusException(HttpStatus.CONFLICT,
                            "技术检查未完成（报告缺失或格式异常），请重试检查后再审核");
                }
                // not_run / null / 未知值：检查状态不可信，不能据此放行
                throw new ResponseStatusException(HttpStatus.CONFLICT,
                        "技术检查尚未完成（当前状态：" + (tech == null || tech.trim().isEmpty() ? "缺失" : tech)
                                + "），请先完成自动检查");
            }
        }
        row.setStatus(accept ? "reviewed" : "rejected");
        // 新三态并行写入（S2.1）：审核结论单独落一列。
        // 旧 status 把"看过了"和"通过"混成一个 reviewed，新字段里 approved/rejected
        // 语义明确；publishStatus 仍保持 draft —— 审核通过不等于已发布。
        row.setReviewStatus(accept ? "approved" : "rejected");
        // 审核结论必须绑定到具体内容。只存 approved 而不存"针对哪一版"，
        // 内容一改审核就名存实亡。这里记下审核时的候选哈希。
        row.setReviewedPayloadHash(accept ? row.getCandidatePayloadHash() : null);
        row.setReviewedBy(reviewer);
        row.setReviewedAt(System.currentTimeMillis());
        row.setReviewNote(withLowScoreMark(row.getQualityScore(), accept, note.trim()));
        ArticleCandidate saved = candidates.save(row);
        // 留痕与状态同事务落库：只写 approved 而不写"谁在何时针对哪一版通过"，
        // 事后无法复核。历史候选没有逐段条目，粒度记为 note_only。
        appendLedger(articleId, candidateId, ArticleReviewLedger.KIND_HUMAN,
                accept ? ArticleReviewLedger.DECISION_APPROVED : ArticleReviewLedger.DECISION_REJECTED,
                reviewer, saved.getCandidatePayloadHash(), ArticleReviewLedger.GRANULARITY_NOTE_ONLY,
                saved.getReviewNote(), Collections.emptyList(), null);
        return saved;
    }

    /**
     * 逐段审核（docs/212）。与整篇 review 的区别只有粒度：
     * 每个机器标记条目都必须有 accepted/rejected 与意见，退回必须写理由。
     * 通过条件仍走同一套技术闸门，不放宽任何既有校验。
     */
    @Transactional
    public ArticleReviewLedger reviewPerParagraph(Integer articleId, Integer candidateId, Long expectedVersion,
                                                  boolean accept, String note,
                                                  List<Map<String, Object>> decisions, String reviewer) {
        ArticleCandidate row = candidates.findById(candidateId).orElseThrow(() ->
                BusinessException.notFound("候选稿不存在"));
        if (!Objects.equals(articleId, row.getArticleId()))
            throw BusinessException.notFound("候选稿不属于该文章");
        if (!"pending_review".equals(row.getStatus()) || expectedVersion == null || !expectedVersion.equals(row.getVersion()))
            throw new ResponseStatusException(HttpStatus.CONFLICT, "候选稿已审核或版本已变化，请刷新");
        if (reviewer == null || reviewer.trim().isEmpty())
            throw new ResponseStatusException(HttpStatus.UNAUTHORIZED, "缺少审核身份");
        List<Map<String, Object>> required = claimReviewItems(row);
        Map<String, Map<String, Object>> byId = new LinkedHashMap<>();
        for (Map<String, Object> decision : decisions == null ? Collections.<Map<String, Object>>emptyList() : decisions) {
            String itemId = decision.get("itemId") == null ? "" : String.valueOf(decision.get("itemId")).trim();
            if (itemId.isEmpty()) throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "审核条目缺少 itemId");
            if (byId.put(itemId, decision) != null)
                throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "审核条目重复：" + itemId);
            String verdict = String.valueOf(decision.get("decision") == null ? "" : decision.get("decision"));
            if (!"accepted".equals(verdict) && !"rejected".equals(verdict))
                throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "条目结论只能是 accepted 或 rejected");
            if ("rejected".equals(verdict)
                    && (decision.get("comment") == null || String.valueOf(decision.get("comment")).trim().isEmpty()))
                throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "退回条目必须写明原因：" + itemId);
        }
        for (Map<String, Object> item : required) {
            String itemId = String.valueOf(item.get("item_id"));
            if (!byId.containsKey(itemId))
                throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "还有条目未审核：" + itemId);
        }
        boolean anyRejected = byId.values().stream()
                .anyMatch(d -> "rejected".equals(String.valueOf(d.get("decision"))));
        boolean approved = accept && !anyRejected;
        if (approved && !byId.isEmpty() && byId.size() < required.size())
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "条目未全部审核，不能通过");

        row.setStatus(approved ? "reviewed" : "rejected");
        row.setReviewStatus(approved ? "approved" : "rejected");
        row.setReviewedPayloadHash(approved ? row.getCandidatePayloadHash() : null);
        row.setReviewedBy(reviewer);
        row.setReviewedAt(System.currentTimeMillis());
        String summary = note == null ? "" : note.trim();
        if (summary.isEmpty()) {
            summary = approved ? "逐段审核通过" : "逐段审核未通过";
        }
        row.setReviewNote(summary);
        candidates.save(row);
        List<Map<String, Object>> merged = mergeDecisions(required, byId);
        return appendLedger(articleId, candidateId, ArticleReviewLedger.KIND_HUMAN,
                approved ? ArticleReviewLedger.DECISION_APPROVED : ArticleReviewLedger.DECISION_REJECTED,
                reviewer, row.getCandidatePayloadHash(),
                required.isEmpty() ? ArticleReviewLedger.GRANULARITY_NOTE_ONLY
                        : ArticleReviewLedger.GRANULARITY_PER_PARAGRAPH,
                summary, merged, null);
    }

    /**
     * 记录 AI 预审材料。
     *
     * <p>只写 ai_precheck 行，decision 永远为空，也不触碰候选的 reviewStatus。
     * 发布闸门按 kind=human_review 查询，AI 材料不可能被当成审核通过。</p>
     */
    @Transactional
    public ArticleReviewLedger recordAiPrecheck(Integer articleId, Integer candidateId,
                                                Map<String, Object> aiReport, String actor) {
        ArticleCandidate row = candidates.findById(candidateId).orElseThrow(() ->
                BusinessException.notFound("候选稿不存在"));
        if (!Objects.equals(articleId, row.getArticleId()))
            throw BusinessException.notFound("候选稿不属于该文章");
        Map<String, Object> payload = aiReport == null ? Collections.<String, Object>emptyMap() : aiReport;
        Object items = payload.get("items");
        return appendLedger(articleId, candidateId, ArticleReviewLedger.KIND_AI_PRECHECK,
                null, actor == null || actor.trim().isEmpty() ? "ai_precheck" : actor,
                row.getCandidatePayloadHash(), ArticleReviewLedger.GRANULARITY_NOTE_ONLY,
                "AI 预审材料，仅供人工审核参考，不构成审核通过", items, payload);
    }

    public List<ArticleReviewLedger> reviewLedger(Integer articleId, Integer candidateId) {
        if (candidateId != null) return ledger.findByCandidateIdOrderByReviewedAtDescIdDesc(candidateId);
        return ledger.findByArticleIdOrderByReviewedAtDescIdDesc(articleId);
    }

    private void requireHumanReviewTrail(ArticleCandidate c) {
        Optional<ArticleReviewLedger> found =
                ledger.findFirstByCandidateIdAndKindAndDecisionOrderByReviewedAtDescIdDesc(
                        c.getId(), ArticleReviewLedger.KIND_HUMAN, ArticleReviewLedger.DECISION_APPROVED);
        ArticleReviewLedger record;
        if (found.isPresent()) {
            record = found.get();
        } else if (c.getReviewedBy() != null && c.getReviewedAt() != null
                && c.getReviewedPayloadHash() != null
                && c.getReviewedPayloadHash().equals(c.getCandidatePayloadHash())) {
            // 留痕表上线前审核过的历史候选：按当时已有的事实补一条 note_only，
            // 写清楚这是补记，不伪造逐段意见。
            record = appendLedger(c.getArticleId(), c.getId(), ArticleReviewLedger.KIND_HUMAN,
                    ArticleReviewLedger.DECISION_APPROVED, c.getReviewedBy(),
                    c.getReviewedPayloadHash(), ArticleReviewLedger.GRANULARITY_NOTE_ONLY,
                    "历史审核记录补记（仅有整篇意见，无逐段条目）", Collections.emptyList(), null);
        } else {
            throw BusinessException.stateConflict("缺少人工审核留痕（审核人/时间/针对版本），不能发布");
        }
        if (record.getPayloadHash() != null && c.getCandidatePayloadHash() != null
                && !record.getPayloadHash().equals(c.getCandidatePayloadHash())) {
            throw BusinessException.reviewStale("审核留痕针对的内容与当前候选不一致，请重新审核");
        }
        if (ArticleReviewLedger.GRANULARITY_PER_PARAGRAPH.equals(record.getGranularity())
                && !allItemsDecided(record.getItemsJson())) {
            throw BusinessException.stateConflict("仍有审核条目未给出结论，不能发布");
        }
    }

    /** 留痕里的逐段条目必须全部 accepted/rejected，且不能有退回项。 */
    private boolean allItemsDecided(String itemsJson) {
        try {
            Object value = mapper.readValue(itemsJson == null ? "[]" : itemsJson, Object.class);
            if (!(value instanceof List) || ((List<?>) value).isEmpty()) return false;
            for (Object item : (List<?>) value) {
                if (!(item instanceof Map)) return false;
                Object decision = ((Map<?, ?>) item).get("human_decision");
                if (!"accepted".equals(decision) && !"rejected".equals(decision)) return false;
                if ("rejected".equals(decision)) return false;
            }
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    /**
     * 公开端逐段证据：只取机械绑定成功、且来源等级允许对外引用的条目。
     *
     * <p>不在这里"补齐"任何东西：候选没有绑定结果就返回空数组，
     * 绝不从文末参考文献倒推出处。verdict 原样保留
     * {@code machine_bound_pending_human_review}，不写成 approved。</p>
     */
    @SuppressWarnings("unchecked")
    private List<Map<String, Object>> publicEvidence(ArticleCandidate c, String lengthType) {
        Map<String, Object> report = parseMap(c.getReportJson());
        Object gc = report.get("generationContext");
        if (!(gc instanceof Map)) return Collections.emptyList();
        Object binding = ((Map<String, Object>) gc).get("claim_binding");
        if (!(binding instanceof Map)) return Collections.emptyList();
        Object raw = ((Map<String, Object>) binding).get("public_evidence");
        if (!(raw instanceof List)) return Collections.emptyList();
        List<Map<String, Object>> evidence = new ArrayList<>();
        for (Object item : (List<Object>) raw) {
            if (!(item instanceof Map)) continue;
            Map<String, Object> row = (Map<String, Object>) item;
            Object views = row.get("views");
            if (views instanceof List && !((List<?>) views).isEmpty()
                    && !((List<?>) views).contains(lengthType)) {
                continue;
            }
            Object sourceRaw = row.get("source");
            if (!(sourceRaw instanceof Map)) continue;
            Map<String, Object> source = (Map<String, Object>) sourceRaw;
            if (source.get("reference") == null || source.get("tier") == null
                    || source.get("fragment") == null
                    || String.valueOf(source.get("fragment")).trim().isEmpty()) {
                continue;
            }
            Map<String, Object> clean = new LinkedHashMap<>();
            clean.put("paragraph_id", row.get("paragraph_id"));
            clean.put("section", row.get("section"));
            clean.put("text", row.get("text"));
            clean.put("views", views == null ? Collections.emptyList() : views);
            Map<String, Object> src = new LinkedHashMap<>();
            src.put("reference", String.valueOf(source.get("reference")));
            src.put("pmid", source.get("pmid") == null ? "" : String.valueOf(source.get("pmid")));
            src.put("doi", source.get("doi") == null ? "" : String.valueOf(source.get("doi")));
            src.put("tier", String.valueOf(source.get("tier")));
            src.put("tier_label", source.get("tier_label") == null
                    ? String.valueOf(source.get("tier")) : String.valueOf(source.get("tier_label")));
            src.put("fragment", String.valueOf(source.get("fragment")));
            src.put("fragment_sha256", source.get("fragment_sha256") == null
                    ? "" : String.valueOf(source.get("fragment_sha256")));
            clean.put("source", src);
            clean.put("verdict", "machine_bound_pending_human_review");
            clean.put("clinical_review_complete", false);
            evidence.add(clean);
        }
        return evidence;
    }

    /** 论断绑定结果的留痕子集；不裁剪逐段条目与公开证据。 */
    private Map<String, Object> slimClaimBinding(Map<?, ?> binding) {
        Map<String, Object> slim = new LinkedHashMap<>();
        for (String key : new String[]{"schema_version", "scope", "article_sha256", "counts", "coverage",
                "hard_fail", "requires_review", "clinical_review_complete",
                "automatic_publication_allowed", "tier_consistency", "review_packet",
                "public_evidence"}) {
            if (binding.containsKey(key)) slim.put(key, binding.get(key));
        }
        Object findings = binding.get("findings");
        if (findings instanceof List) {
            List<Object> hard = new ArrayList<>();
            for (Object item : (List<?>) findings) {
                if (item instanceof Map && "hard_fail".equals(((Map<?, ?>) item).get("severity"))) {
                    hard.add(item);
                }
            }
            slim.put("hard_findings", hard);
        }
        Object references = binding.get("references");
        if (references instanceof List) slim.put("references", references);
        return slim;
    }

    /** 从候选报告的 generationContext.claim_binding.review_packet.items 取待审条目。 */
    @SuppressWarnings("unchecked")
    private List<Map<String, Object>> claimReviewItems(ArticleCandidate row) {
        Map<String, Object> report = parseMap(row.getReportJson());
        Object gc = report.get("generationContext");
        if (!(gc instanceof Map)) return Collections.emptyList();
        Object claimBinding = ((Map<String, Object>) gc).get("claim_binding");
        if (!(claimBinding instanceof Map)) return Collections.emptyList();
        Object packet = ((Map<String, Object>) claimBinding).get("review_packet");
        if (!(packet instanceof Map)) return Collections.emptyList();
        Object items = ((Map<String, Object>) packet).get("items");
        if (!(items instanceof List)) return Collections.emptyList();
        List<Map<String, Object>> rows = new ArrayList<>();
        for (Object item : (List<Object>) items) {
            if (item instanceof Map) rows.add((Map<String, Object>) item);
        }
        return rows;
    }

    private List<Map<String, Object>> mergeDecisions(List<Map<String, Object>> required,
                                                     Map<String, Map<String, Object>> byId) {
        List<Map<String, Object>> merged = new ArrayList<>();
        for (Map<String, Object> item : required) {
            Map<String, Object> row = new LinkedHashMap<>(item);
            Map<String, Object> decision = byId.get(String.valueOf(item.get("item_id")));
            if (decision != null) {
                row.put("human_decision", decision.get("decision"));
                row.put("comment", decision.get("comment") == null ? "" : decision.get("comment"));
            }
            merged.add(row);
        }
        return merged;
    }

    private ArticleReviewLedger appendLedger(Integer articleId, Integer candidateId, String kind,
                                             String decision, String reviewer, String payloadHash,
                                             String granularity, String note, Object items, Object ai) {
        ArticleReviewLedger record = new ArticleReviewLedger();
        record.setArticleId(articleId);
        record.setCandidateId(candidateId);
        record.setKind(kind);
        record.setDecision(decision);
        record.setReviewer(reviewer);
        record.setReviewedAt(System.currentTimeMillis());
        record.setPayloadHash(payloadHash);
        record.setGranularity(granularity);
        record.setNote(note);
        record.setItemsJson(writeJson(items));
        record.setAiPrecheckJson(ai == null ? null : writeJson(ai));
        record.setSchemaVersion(1);
        return ledger.save(record);
    }

    private String writeJson(Object value) {
        try {
            return mapper.writeValueAsString(value == null ? Collections.emptyList() : value);
        } catch (Exception e) {
            throw new IllegalStateException("审核留痕序列化失败", e);
        }
    }

    @SuppressWarnings("unchecked")
    private Map<String, Object> parseMap(String json) {
        if (json == null || json.trim().isEmpty()) return Collections.emptyMap();
        try {
            Object value = mapper.readValue(json, Object.class);
            return value instanceof Map ? (Map<String, Object>) value : Collections.emptyMap();
        } catch (Exception e) {
            return Collections.emptyMap();
        }
    }

    /**
     * 低分放行留痕。
     *
     * 新口径下分数不再是阻断项，但"分数偏低仍然通过"是个需要事后能查到的决定 ——
     * 否则出了问题没法回答"这篇当时为什么放行"。所以在审核意见末尾追加一条机器可读的
     * 标记，既不打断审核人写自己的理由，也让审计时能一眼筛出来。
     */
    private static String withLowScoreMark(Integer score, boolean accept, String note) {
        if (!accept || score == null || score >= ArticlePublishGate.MIN_SCORE) return note;
        String mark = "〔低分放行：质量分 " + score + "，低于 " + ArticlePublishGate.MIN_SCORE + "，审核人已确认〕";
        // 审核意见上限 2000 字，追加后可能溢出：保尾部标记，截断正文
        int room = 2000 - mark.length() - 1;
        String body = note.length() > room ? note.substring(0, Math.max(0, room)) : note;
        return body.isEmpty() ? mark : body + " " + mark;
    }

    /** 正文里是否有 [1] [2] 这类引用标记 */
    private static boolean hasCitationMarkers(String content) {
        return content != null && content.matches("(?s).*\\[\\d+\\].*");
    }

    /**
     * 把审核通过的候选发布成线上文章。
     *
     * 为什么需要它
     * ------------
     * 在此之前，「审核通过」之后**没有任何后续动作** —— 候选停在 article_candidate 表里，
     * 管理员要上线得手动点"编辑"、把内容贴进文章、再保存。也就是说：
     * 三态里"审核"和"发布"其实是同一个动作的两个半截，中间靠人工搬运。
     *
     * 这个方法是那条缺失的链路。发布前校验技术检查与专业审核都通过，
     * 发布时先存旧文章快照（覆盖式写入，发错了要能回滚）。
     *
     * 注意 publishStatus 和 reviewStatus 是两件事：审核通过只是"可以发布"，
     * 发布才是"已经上线"。
     */
    @Transactional
    public Article publish(Integer articleId, Integer candidateId, String reviewer) {
        return publish(articleId, candidateId, null, reviewer);
    }

    /**
     * @param expectedArticleRevision 前端读到的原稿版本。传了就做 CAS 校验：
     *                                与当前版本不一致说明有人在这期间改过原稿，
     *                                直接拒绝而不是覆盖别人的修改。传 null 时跳过
     *                                （候选自身的 baseArticleRevision 仍会校验）。
     */
    @Transactional
    public Article publish(Integer articleId, Integer candidateId,
                           Long expectedArticleRevision, String reviewer) {
        return publish(articleId, candidateId, expectedArticleRevision, null, reviewer);
    }

    /**
     * @param idempotencyKey 客户端生成的幂等键。同一个键重复请求只执行一次 ——
     *                       避免"发布成功但响应丢失"时用户重发造成二次发布。
     */
    @Transactional
    public Article publish(Integer articleId, Integer candidateId,
                           Long expectedArticleRevision, String idempotencyKey, String reviewer) {
        // 请求摘要：同一个键必须对应同一个请求，否则不能假装成功
        String requestHash = ContentHash.sha256(articleId + "|" + candidateId + "|"
                + (expectedArticleRevision == null ? "any" : String.valueOf(expectedArticleRevision)));

        // 幂等认领：这个键已经用过，说明上一次其实成功了，直接返回当前文章
        if (idempotencyKey != null && !idempotencyKey.trim().isEmpty()) {
            Optional<ArticlePublication> done = publications.findByIdempotencyKey(idempotencyKey.trim());
            if (done.isPresent()) {
                if (!Objects.equals(articleId, done.get().getArticleId())) {
                    throw BusinessException.idempotencyConflict("幂等键已被其他文章使用，请换一个键");
                }
                // 键相同但请求不同：客户端把键复用到别的操作上了，不能静默返回旧结果
                if (done.get().getRequestHash() != null
                        && !done.get().getRequestHash().equals(requestHash)) {
                    throw BusinessException.idempotencyConflict("该幂等键已用于另一个发布请求，请换一个键");
                }
                return articles.findById(articleId).orElseThrow(() ->
                        BusinessException.notFound("文章不存在"));
            }
        }
        ArticleCandidate c = candidates.findById(candidateId).orElseThrow(() ->
                BusinessException.notFound("候选稿不存在"));
        if (!Objects.equals(articleId, c.getArticleId()))
            throw BusinessException.notFound("候选稿不属于该文章");
        if (reviewer == null || reviewer.trim().isEmpty())
            throw BusinessException.unauthorized("缺少发布身份");

        if ("published".equals(c.getPublishStatus()))
            throw BusinessException.stateConflict("该候选已发布，请勿重复操作");
        if (!ArticlePublishGate.TECH_PASSED.equals(c.getTechnicalStatus()))
            throw BusinessException.stateConflict("技术检查未通过或未完成，不能发布");
        if (!"approved".equals(c.getReviewStatus()))
            throw BusinessException.stateConflict("尚未通过专业审核，不能发布");
        // 审核必须绑定到具体内容：approved 只是一个标签，没有哈希就不知道它针对哪一版。
        // 内容在审核之后被改过，两个哈希对不上 → 审核失效，必须重新审。
        if (c.getReviewedPayloadHash() != null && c.getCandidatePayloadHash() != null
                && !c.getReviewedPayloadHash().equals(c.getCandidatePayloadHash())) {
            c.setReviewStatus("stale");
            candidates.save(c);
            throw BusinessException.reviewStale("候选内容在审核后已变化，审核结论失效，请重新审核");
        }
        // 审核留痕闸门（docs/212）：approved 必须能追到"谁、何时、针对哪一版"。
        // 只认 kind=human_review；AI 预审行永远不满足这个查询。
        requireHumanReviewTrail(c);
        // 来源复核闸门（docs/349 §4.5 方案 A、docs/350）：候选里的 foodDataset 只是
        // "生成那一刻"的快照。撤回/驳回/删档发生在生成之后，不回查就会把已撤回来源的
        // 数值推到公开面。放在所有既有闸门之后：不改变原有报错优先级。
        requireSourcesUsable(c);

        Article article = articles.findById(articleId).orElseThrow(() ->
                BusinessException.notFound("文章不存在"));

        // CAS：原稿在"生成候选 → 审核 → 发布"这段期间被改过，候选内容就是过期的。
        // 两个来源都查：候选自己记的基线（一定有）、前端带过来的预期版本（可选）。
        int currentRev = article.getContentRevision() == null ? 0 : article.getContentRevision();
        if (c.getBaseArticleRevision() != null && c.getBaseArticleRevision() != currentRev) {
            throw BusinessException.articleChanged("候选基于的原稿版本已变化（候选基线 " + c.getBaseArticleRevision()
                    + "，当前 " + currentRev + "），请重新生成候选");
        }
        if (expectedArticleRevision != null && expectedArticleRevision != currentRev) {
            throw BusinessException.articleChanged("原稿已被修改（当前版本 " + currentRev + "，你看到的 "
                    + expectedArticleRevision + "），请刷新后重试");
        }

        Map<String, Object> cand;
        try {
            cand = mapper.readValue(c.getCandidateJson(), Map.class);
        } catch (Exception e) {
            throw BusinessException.invalidPayload("候选内容不可用，无法发布");
        }
        String content = cand.get("content") == null ? "" : String.valueOf(cand.get("content"));
        String summary = cand.get("summary") == null ? "" : String.valueOf(cand.get("summary"));
        String lengthType = cand.get("lengthType") == null
                ? article.getLengthType() : String.valueOf(cand.get("lengthType"));
        if (content.trim().isEmpty())
            throw BusinessException.invalidPayload("候选内容为空，不能发布");

        // 覆盖式写入前先留快照。用统一的 ArticleSnapshot，回滚时按同一口径还原。
        Map<String, Object> beforeSnapshot = ArticleSnapshot.toMap(article);
        String beforeHash = article.getContentHash();
        int fromRevision = currentRev;
        String beforeJson;
        try {
            beforeJson = mapper.writeValueAsString(beforeSnapshot);
        } catch (Exception e) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "旧版本快照失败，已中止发布");
        }
        // 候选上也留一份，方便单看候选时知道它覆盖了什么
        c.setPreviousArticleJson(beforeJson);

        // 引用同步（T4）：正文换了，旧引用就不一定还成立。
        // 三种情况必须区分开，不能一律沿用旧 sourcesJson：
        //   有来源        → 用候选的
        //   无来源且无引用标记 → 明确写空数组（这是"确定没有引用"，不是"忘了填"）
        //   无来源但有引用标记 → 拒绝（正文指着 [1][2]，却没有任何来源可对）
        List<String> sources = new ArrayList<>();
        Object rawSources = cand.get("sources");
        if (rawSources instanceof List) {
            for (Object item : (List<?>) rawSources) {
                if (item != null && !String.valueOf(item).trim().isEmpty()) {
                    sources.add(String.valueOf(item));
                }
            }
        }
        if (sources.isEmpty() && hasCitationMarkers(content)) {
            throw BusinessException.invalidPayload("正文含引用标记但候选未提供来源，不能发布（旧引用不能沿用）");
        }
        String sourcesJson;
        try {
            sourcesJson = mapper.writeValueAsString(sources);
        } catch (Exception e) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "引用序列化失败，已中止发布");
        }
        // 公开端逐段证据：只取本次候选里机械绑定成功、等级允许对外引用的条目。
        String evidenceJson = writeJson(publicEvidence(c, lengthType));

        // 用**投影对象**算哈希，不动持久化实体 —— 实体一旦被改，JPA 脏检查可能在
        // CAS 之前把它 flush 出去，CAS 就白做了。
        // 先整行复制，再覆盖内容字段：这样浏览量、点赞、分类等"不参与 CAS 但属于文章状态"
        // 的字段不会丢（否则返回给前端的对象里浏览量会变成 0）。
        Article projected = new Article();
        BeanUtils.copyProperties(article, projected);
        projected.setContent(content);
        projected.setSummary(summary);
        if ("short".equals(lengthType)) {
            projected.setContentShort(content);
            projected.setSummaryShort(summary);
        } else if ("long".equals(lengthType)) {
            projected.setContentLong(content);
            projected.setSummaryLong(summary);
        } else {
            projected.setContentMedium(content);
            projected.setSummaryMedium(summary);
        }
        projected.setSourcesJson(sourcesJson);
        projected.setEvidenceJson(evidenceJson);
        int wordCount = ArticleSplitUtil.countChinese(content);
        projected.setWordCount(wordCount);

        String newShort = projected.getContentShort();
        String newMedium = projected.getContentMedium();
        String newLong = projected.getContentLong();
        String sumShort = projected.getSummaryShort();
        String sumMedium = projected.getSummaryMedium();
        String sumLong = projected.getSummaryLong();
        String newHash = ContentHash.of(projected);
        int newRevision = currentRev + 1;

        // 真正的 CAS：条件在 WHERE 里，由数据库保证并发下只有一个能成功。
        // 之前是"读出来比对再 save"，两个请求同时读到同一版本会都成功。
        int affected = articles.casUpdateContent(articleId, currentRev,
                content, summary, newShort, newMedium, newLong,
                sumShort, sumMedium, sumLong,
                sourcesJson, wordCount, newRevision, newHash,
                ArticlePublishGate.STATUS_PUBLISHED, LocalDate.now());
        if (affected != 1) {
            throw BusinessException.articleChanged("原稿在发布过程中被他人修改，请刷新后重试");
        }
        // 证据列单独写：它不参与内容哈希，但必须与这次发布的内容同批落库。
        articles.updateEvidence(articleId, evidenceJson);

        projected.setId(articleId);
        projected.setStatus(ArticlePublishGate.STATUS_PUBLISHED);
        projected.setContentRevision(newRevision);
        projected.setContentHash(newHash);
        projected.setUpdatedAt(LocalDate.now());

        c.setPublishStatus("published");
        c.setPublishAt(System.currentTimeMillis());
        candidates.save(c);

        // 写发布记录（只追加）。这是"这篇文章被谁在什么时候改成什么"的唯一事实来源，
        // 也是回滚的依据 —— 候选上的 previousArticleJson 只够回滚最近一次。
        recordPublication(articleId, candidateId, fromRevision, projected.getContentRevision(),
                beforeJson, beforeHash, projected.getContentHash(),
                c.getReviewedBy() + "@" + String.valueOf(c.getReviewedPayloadHash()),
                reviewer, idempotencyKey, requestHash, "PUBLISH", null, null);
        return projected;
    }

    // ---------------- 来源复核（docs/349 §4.5、docs/350） ----------------

    /**
     * 发布前回查候选引用的食物是否<b>当前</b>仍可用于数值图表。
     *
     * <p>生成时 confirmed 只说明"那一刻可用"。撤回 / 驳回 / 删档发生在生成之后时，
     * 候选里的 {@code foodDataset} 还是旧快照 —— 不回查就会在来源已撤回的情况下
     * 把引用它的图表推上公开面（docs/349 §4.4 实测过）。</p>
     *
     * <p>判据与生成侧共用 {@link FoodBasisGate}，执行流程共用 {@link FoodSourceGuard}
     * （docs/351 把它也接到了人工编辑与回滚上），这里只给措辞。
     * 失败一律拒绝（fail-closed）：判不了就不放行，不静默当作已批准。</p>
     */
    private void requireSourcesUsable(ArticleCandidate c) {
        foodGate.requireUsable(referencedFoodIds(c.getReportJson()), "候选引用的食物", "不能发布");
    }

    /**
     * 已发布文章里，候选引用了非 confirmed 食物的清单（docs/350）。
     *
     * <p><b>只读</b>：不自动下架、不改文章状态、不改候选状态。撤回自动下架的误伤面
     * 太大（一条食物撤回可能牵动多篇文章），所以这里只负责"查得出来"，由人决定怎么处置。</p>
     *
     * <p>不加标记字段，按读取时现算：食物状态随时可能变，落库的标记立刻就旧了；
     * 而且当前没有产品化的撤回入口（docs/349 §4.6），也就没有地方去刷新标记。</p>
     */
    @Transactional(readOnly = true)
    public Map<String, Object> publishedSourcesNeedingReview() {
        List<ArticleCandidate> published = candidates.findByPublishStatus("published");
        List<Map<String, Object>> items = new ArrayList<>();
        Set<Integer> affectedArticles = new LinkedHashSet<>();
        for (ArticleCandidate c : published) {
            Map<String, Object> dataset = foodDataset(c.getReportJson());
            List<Map<String, Object>> stale = foodGate.staleFoods(referencedFoodIds(c.getReportJson()));
            if (stale.isEmpty()) continue;
            Article article = articles.findById(c.getArticleId()).orElse(null);
            Map<String, Object> item = new LinkedHashMap<>();
            item.put("articleId", c.getArticleId());
            item.put("articleTitle", article == null ? null : article.getTitle());
            // 文章现在还是不是公开状态，决定这条要不要优先处理；不代替人判断。
            item.put("articleStatus", article == null ? null : article.getStatus());
            item.put("candidateId", c.getId());
            item.put("publishAt", c.getPublishAt());
            item.put("datasetId", dataset == null ? null : dataset.get("dataset_id"));
            item.put("staleFoods", stale);
            items.add(item);
            affectedArticles.add(c.getArticleId());
        }
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("scannedCandidates", published.size());
        result.put("affectedCandidates", items.size());
        result.put("affectedArticles", affectedArticles.size());
        result.put("items", items);
        return result;
    }

    /** 候选报告里的 foodDataset（生成时冻结的数据集）；没有就是 null。 */
    @SuppressWarnings("unchecked")
    private Map<String, Object> foodDataset(String reportJson) {
        Object dataset = parseMap(reportJson).get("foodDataset");
        return dataset instanceof Map ? (Map<String, Object>) dataset : null;
    }

    /**
     * 候选引用的食物 ID：只取 {@code foodDataset.rows[].food_id}。
     *
     * <p>没有数据集（未选食物生成）就是空集合 —— 这类候选本来就不含数值图表，
     * 不该因为"没有可核的东西"被拦。</p>
     */
    @SuppressWarnings("unchecked")
    private List<Integer> referencedFoodIds(String reportJson) {
        Map<String, Object> dataset = foodDataset(reportJson);
        if (dataset == null) return Collections.emptyList();
        Object rows = dataset.get("rows");
        if (!(rows instanceof List)) return Collections.emptyList();
        Set<Integer> ids = new LinkedHashSet<>();
        for (Object row : (List<?>) rows) {
            if (!(row instanceof Map)) continue;
            Object id = ((Map<String, Object>) row).get("food_id");
            if (id instanceof Integer && (Integer) id > 0) ids.add((Integer) id);
        }
        return new ArrayList<>(ids);
    }

    private void recordPublication(Integer articleId, Integer candidateId,
                                   Integer fromRevision, Integer toRevision,
                                   String beforeSnapshot, String beforeHash, String afterHash,
                                   String reviewReference, String publisher,
                                   String idempotencyKey, String requestHash, String eventType,
                                   Integer rollbackOf, String rollbackReason) {
        ArticlePublication pub = new ArticlePublication();
        pub.setArticleId(articleId);
        pub.setCandidateId(candidateId);
        pub.setFromRevision(fromRevision);
        pub.setToRevision(toRevision);
        pub.setBeforeSnapshot(beforeSnapshot);
        try {
            Article cur = articles.findById(articleId).orElse(null);
            pub.setAfterSnapshot(cur == null ? null : mapper.writeValueAsString(ArticleSnapshot.toMap(cur)));
        } catch (Exception ignored) {
            // 留档失败不影响发布本身：afterSnapshot 只是便于对比，不是回滚依据
        }
        pub.setBeforeHash(beforeHash);
        pub.setAfterHash(afterHash);
        pub.setReviewReference(reviewReference);
        pub.setPublisherId(publisher);
        pub.setPublishedAt(System.currentTimeMillis());
        pub.setIdempotencyKey(idempotencyKey == null || idempotencyKey.trim().isEmpty()
                ? null : idempotencyKey.trim());
        pub.setRequestHash(requestHash);
        pub.setEventType(eventType);
        pub.setRollbackOf(rollbackOf);
        pub.setRollbackReason(rollbackReason);
        publications.save(pub);
    }

    /**
     * 回滚到某次发布之前的内容（T5）。
     *
     * 规则：
     * 1. 只能回滚到"某次发布之前"的状态，不是"回滚到任意历史版本"
     * 2. **当前版本必须仍是那次发布产出的版本** —— 发布之后又有人编辑过，
     *    就不能直接回滚，否则会把别人的修改一起抹掉（应提示先处理后续编辑）
     * 3. 回滚本身也是一次内容写入：版本继续往前走，并写一条 ROLLBACK 事件，
     *    不抹掉"曾经发布过"这个事实
     * 4. 不回退浏览量、点赞、收藏
     */
    @Transactional
    public Article rollback(Integer articleId, Integer publicationId, Long expectedArticleRevision,
                            String reason, String idempotencyKey, String operator) {
        ArticlePublication target = publications.findById(publicationId).orElseThrow(() ->
                BusinessException.notFound("发布记录不存在"));
        if (!Objects.equals(articleId, target.getArticleId()))
            throw BusinessException.notFound("发布记录不属于该文章");
        if (operator == null || operator.trim().isEmpty())
            throw BusinessException.unauthorized("缺少操作身份");
        if (target.getBeforeSnapshot() == null || target.getBeforeSnapshot().trim().isEmpty())
            throw BusinessException.stateConflict("该次发布没有可用快照，无法回滚（历史数据缺少恢复信息）");

        if (idempotencyKey != null && !idempotencyKey.trim().isEmpty()) {
            Optional<ArticlePublication> done = publications.findByIdempotencyKey(idempotencyKey.trim());
            if (done.isPresent()) {
                return articles.findById(articleId).orElseThrow(() ->
                        BusinessException.notFound("文章不存在"));
            }
        }

        Article article = articles.findById(articleId).orElseThrow(() ->
                BusinessException.notFound("文章不存在"));
        int currentRev = article.getContentRevision() == null ? 0 : article.getContentRevision();

        if (expectedArticleRevision != null && expectedArticleRevision != currentRev) {
            throw BusinessException.articleChanged("文章已被修改（当前版本 " + currentRev + "，你看到的 "
                    + expectedArticleRevision + "），请刷新后重试");
        }
        if (target.getToRevision() != null && target.getToRevision() != currentRev) {
            throw BusinessException.articleChanged("该次发布之后文章又被修改过（当前 " + currentRev + "，那次产出 "
                    + target.getToRevision() + "），不能直接回滚，请先处理后续修改");
        }

        Map<String, Object> before;
        try {
            before = mapper.readValue(target.getBeforeSnapshot(), Map.class);
        } catch (Exception e) {
            throw BusinessException.stateConflict("快照内容不可用，无法回滚");
        }

        String curSnapshot;
        try {
            curSnapshot = mapper.writeValueAsString(ArticleSnapshot.toMap(article));
        } catch (Exception e) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "当前内容快照失败，已中止回滚");
        }
        String curHash = article.getContentHash();
        int fromRev = currentRev;

        // 同样用投影对象 + 数据库级 CAS：回滚期间如果又有人改了文章，必须失败而不是覆盖。
        Article projected = new Article();
        BeanUtils.copyProperties(article, projected);
        ArticleSnapshot.apply(projected, before);
        // 回滚会把旧快照里的正文重新写回公开面，那份正文里的图表同样要过食物门禁
        // （docs/351）。fail-closed：历史版本引用的食物现在不是 confirmed 就拦 ——
        // 宁可这次滚不回去，也不把已撤回来源的数值重新推上线。
        foodGate.requireContentsUsable(ArticleSnapshot.contentFields(projected), "不能回滚");
        String newHash = ContentHash.of(projected);
        int newRevision = fromRev + 1;

        int affected = articles.casUpdateContent(articleId, fromRev,
                projected.getContent(), projected.getSummary(),
                projected.getContentShort(), projected.getContentMedium(), projected.getContentLong(),
                projected.getSummaryShort(), projected.getSummaryMedium(), projected.getSummaryLong(),
                projected.getSourcesJson(), projected.getWordCount(),
                newRevision, newHash,
                article.getStatus(), LocalDate.now());
        if (affected != 1) {
            throw BusinessException.articleChanged("文章在回滚过程中被他人修改，请刷新后重试");
        }
        // 证据与正文一起回退；否则读者会看到旧正文配着新证据。
        articles.updateEvidence(articleId, projected.getEvidenceJson());
        projected.setId(articleId);
        projected.setContentRevision(newRevision);
        projected.setContentHash(newHash);
        projected.setStatus(article.getStatus());
        projected.setUpdatedAt(LocalDate.now());

        recordPublication(articleId, null, fromRev, projected.getContentRevision(),
                curSnapshot, curHash, projected.getContentHash(),
                "rollback-of-" + publicationId, operator, idempotencyKey,
                ContentHash.sha256("rollback|" + articleId + "|" + publicationId),
                "ROLLBACK", publicationId, reason);
        return projected;
    }

    /**
     * 撤回（下线）已发布文章（WP-01）。
     *
     * 与回滚的区别：回滚是"换成旧内容但继续公开"，撤回是"内容留档、公开面消失"。
     * 因此这里不还原快照，只把 status 推进到 withdrawn，并留一条 WITHDRAW 事件，
     * 保证"谁在什么时候为什么下线"可追溯。
     *
     * 约束：
     * 1. 只有当前是 published 的文章可以撤回，重复撤回直接拒绝（幂等键重放除外）
     * 2. 必须写原因——下线是破坏性操作，没有原因的事后无法审计
     * 3. 版本号继续前进：撤回也是一次状态写入，旧的候选不能凭旧基线重新发布
     * 4. 最近一次发布所用的候选同步标记为 withdrawn，避免候选列表仍显示"已发布"
     */
    @Transactional
    public Article withdraw(Integer articleId, Long expectedArticleRevision,
                            String reason, String idempotencyKey, String operator) {
        String requestHash = ContentHash.sha256("withdraw|" + articleId + "|"
                + (expectedArticleRevision == null ? "any" : String.valueOf(expectedArticleRevision)));

        if (idempotencyKey != null && !idempotencyKey.trim().isEmpty()) {
            Optional<ArticlePublication> done = publications.findByIdempotencyKey(idempotencyKey.trim());
            if (done.isPresent()) {
                if (!Objects.equals(articleId, done.get().getArticleId())) {
                    throw BusinessException.idempotencyConflict("幂等键已被其他文章使用，请换一个键");
                }
                if (done.get().getRequestHash() != null
                        && !done.get().getRequestHash().equals(requestHash)) {
                    throw BusinessException.idempotencyConflict("该幂等键已用于另一个撤回请求，请换一个键");
                }
                return articles.findById(articleId).orElseThrow(() ->
                        BusinessException.notFound("文章不存在"));
            }
        }

        if (operator == null || operator.trim().isEmpty())
            throw BusinessException.unauthorized("缺少操作身份");
        if (reason == null || reason.trim().isEmpty())
            throw BusinessException.invalidPayload("撤回必须填写原因");

        Article article = articles.findById(articleId).orElseThrow(() ->
                BusinessException.notFound("文章不存在"));
        if (!ArticlePublishGate.STATUS_PUBLISHED.equals(article.getStatus()))
            throw BusinessException.stateConflict("文章当前不是公开状态，无需撤回");
        int currentRev = article.getContentRevision() == null ? 0 : article.getContentRevision();
        if (expectedArticleRevision != null && expectedArticleRevision != currentRev) {
            throw BusinessException.articleChanged("文章已被修改（当前版本 " + currentRev + "，你看到的 "
                    + expectedArticleRevision + "），请刷新后重试");
        }

        String curSnapshot;
        try {
            curSnapshot = mapper.writeValueAsString(ArticleSnapshot.toMap(article));
        } catch (Exception e) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "当前内容快照失败，已中止撤回");
        }
        String storedHash = article.getContentHash() == null
                ? ContentHash.of(article) : article.getContentHash();
        String contentHash = ContentHash.of(article);
        int newRevision = currentRev + 1;

        // 内容不变，只改状态；CAS 仍然用版本号兜住并发编辑。
        int affected = articles.casUpdateContent(articleId, currentRev,
                article.getContent(), article.getSummary(),
                article.getContentShort(), article.getContentMedium(), article.getContentLong(),
                article.getSummaryShort(), article.getSummaryMedium(), article.getSummaryLong(),
                article.getSourcesJson(), article.getWordCount(),
                newRevision, contentHash,
                STATUS_WITHDRAWN, LocalDate.now());
        if (affected != 1) {
            throw BusinessException.articleChanged("文章在撤回过程中被他人修改，请刷新后重试");
        }

        Integer candidateId = markPublishedCandidateWithdrawn(articleId);

        recordPublication(articleId, candidateId, currentRev, newRevision,
                curSnapshot, storedHash, contentHash,
                "withdraw", operator, idempotencyKey, requestHash,
                "WITHDRAW", null, reason);

        Article projected = new Article();
        BeanUtils.copyProperties(article, projected);
        projected.setId(articleId);
        projected.setStatus(STATUS_WITHDRAWN);
        projected.setContentRevision(newRevision);
        projected.setContentHash(contentHash);
        projected.setUpdatedAt(LocalDate.now());
        return projected;
    }

    /**
     * 找到最近一次 PUBLISH 事件对应的候选，并标记为 withdrawn。
     * 找不到（历史数据/手工发布）就返回 null，不影响撤回本身。
     */
    private Integer markPublishedCandidateWithdrawn(Integer articleId) {
        List<ArticlePublication> history = publications.findByArticleIdOrderByPublishedAtDesc(articleId);
        if (history == null) return null;
        for (ArticlePublication pub : history) {
            if (!"PUBLISH".equals(pub.getEventType()) || pub.getCandidateId() == null) continue;
            ArticleCandidate c = candidates.findById(pub.getCandidateId()).orElse(null);
            if (c != null) {
                c.setPublishStatus("withdrawn");
                candidates.save(c);
            }
            return pub.getCandidateId();
        }
        return null;
    }

    @SuppressWarnings("unchecked")
    public ArticleCandidate stage(Integer articleId, Map<String, Object> payload) {
        Article original = articles.findById(articleId).orElseThrow(() ->
                BusinessException.notFound("文章不存在"));
        return stageSnapshot(original, payload);
    }

    /** The caller supplies the detached original captured before a long model request. */
    ArticleCandidate stageSnapshot(Article original, Map<String, Object> payload) {
        return stageSnapshot(original, payload, null);
    }

    /**
     * 带生成任务的候选暂存（docs/141）。
     *
     * <p>{@code generationId} 非空时有两层保护：</p>
     * <ol>
     *   <li><b>幂等</b>：这个任务已经产出过候选就直接返回它 ——
     *       覆盖"保存成功但响应丢失，调用方重试"的场景，不会插出第二条。</li>
     *   <li><b>可追溯</b>：候选上记下 generationId，能反查它对应的产物与输入。</li>
     * </ol>
     */
    ArticleCandidate stageSnapshot(Article original, Map<String, Object> payload, String generationId) {
        String genId = generationId == null ? null : generationId.trim();
        if (genId != null && genId.isEmpty()) genId = null;
        // ① 幂等：同一任务已有候选 → 直接返回，不重复插入
        if (genId != null) {
            ArticleCandidate existing = candidates.findFirstByGenerationId(genId).orElse(null);
            if (existing != null) {
                log.info("生成任务已有候选，直接复用 generationId={} candidateId={}", genId, existing.getId());
                return existing;
            }
        }

        // ② 隔离测试的保存故障注入。
        //    **抛 500 而不是 400**：这是服务端保存失败，不是调用方输入错误。
        //    对外消息里**不带磁盘路径/环境变量值**，完整信息只进日志 ——
        //    路径会泄漏部署结构，而调用方拿它也没用。
        if (faultSwitch.candidateSaveShouldFail()) {
            log.error("TEST_INJECTED_SAVE_FAILURE: 候选保存故障注入生效 flag={} articleId={} generationId={}",
                    faultSwitch.flagPathForLog(), original.getId(), genId);
            throw BusinessException.candidateSaveFailed(genId,
                    "候选保存失败，生成产物已保留；可用同一 generationId 重试（不会重新调用模型）");
        }

        Integer articleId = original.getId();
        Object raw = payload == null ? null : payload.get("response");
        if (!(raw instanceof String) || ((String) raw).trim().isEmpty()) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "母稿不能为空");
        }
        ArticleSplitUtil.SplitResult split = ArticleSplitUtil.splitMotherDraft((String) raw, original.getAudience());
        if (split == null) throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "母稿拆分失败");
        ArticleSplitUtil.ValidationResult validation = ArticleSplitUtil.validate(split);
        Map<String, Object> aiValidation = payload.get("validation") instanceof Map
                ? (Map<String, Object>) payload.get("validation") : null;
        ArticlePublishGate.Decision decision = ArticlePublishGate.evaluate(validation, aiValidation);
        String length = original.getLengthType();
        String content;
        if ("short".equals(length)) content = split.shortText;
        else if ("medium".equals(length)) content = split.mediumText;
        else if ("long".equals(length)) content = split.longText;
        else throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "未知篇幅类型");
        Map<String, Object> candidate = new LinkedHashMap<>();
        candidate.put("content", content);
        candidate.put("summary", split.summaries.get(length));
        candidate.put("sources", split.refs);
        candidate.put("category", split.meta.getOrDefault("分类", original.getCategory()));
        candidate.put("lengthType", length);
        Map<String, Object> report = new LinkedHashMap<>();
        report.put("gateStatus", decision.getStatus());
        // 技术四态也放进报告：前端据此区分"稿子有问题"和"检查没跑成"，
        // 后者应该提示重试而不是让营养师去改内容。
        report.put("technicalStatus", decision.getTechnicalStatus());
        report.put("blockers", decision.getBlockers());
        report.put("warnings", decision.getWarnings());
        report.put("aiValidation", aiValidation);
        report.put("pipelineVersion", payload.get("pipeline_version"));
        report.put("foodDataset", payload.get("food_dataset"));
        report.put("publicationAllowed", false);
        report.put("scope", "single_article");
        report.put("motherDraft", raw);
        report.put("motherDraftSha256", ContentHash.sha256((String) raw));
        // Preserve audit evidence without copying private paths or arbitrary upstream fields.
        Map<String, Object> generationContext = new LinkedHashMap<>();
        for (String key : new String[]{"checkpoint_id", "input_sha256", "article_plan", "plan_report",
                "generation_strategy", "claim_ledger", "claim_review", "medical_interpretation_review", "paragraph_claim_report",
                "retrieval_report", "article_topic_report", "evidence_pack_report", "evidence_gate_report",
                "scope_report", "chart_normalization_report", "tokens"}) {
            if (payload.containsKey(key)) generationContext.put(key, payload.get(key));
        }
        // 论断绑定结果只留审核与公开端要用的部分：全量 claims 太大，
        // 但逐段条目、公开证据、三档溯源必须完整，否则审核与展示都会失真。
        Object claimBinding = payload.get("claim_binding");
        if (claimBinding instanceof Map) {
            generationContext.put("claim_binding", slimClaimBinding((Map<?, ?>) claimBinding));
        }
        report.put("generationContext", generationContext);
        ArticleCandidate row = new ArticleCandidate();
        row.setArticleId(articleId);
        // 记下产出这份候选的生成任务，供重试去重与追溯
        row.setGenerationId(genId);
        // Even a high score always requires human review. Missing AI validation is never acceptance.
        // 旧字段照旧写（兼容窗口内读路径还在用它），语义不变。
        row.setStatus(ArticlePublishGate.STATUS_REJECTED.equals(decision.getStatus()) ? "rejected" : "pending_review");
        // 新三态并行写入（S2.1）：只是把同一个判定结果拆成三个维度存下来，
        // 不改任何准入行为。读路径切过去之后，旧 status 就可以退役了。
        row.setTechnicalStatus(decision.getTechnicalStatus());
        row.setReviewStatus("pending");
        row.setPublishStatus("draft");
        // 冻结生成时读到的原稿版本 —— 生成可能跑很久，期间原稿被改过的话，
        // 这份候选就是"针对旧原稿"的，发布时必须能被发现（CAS 用 baseArticleRevision）。
        row.setBaseArticleRevision(original.getContentRevision() == null ? 0 : original.getContentRevision());
        row.setBaseArticleHash(ContentHash.of(original));
        try {
            row.setCandidatePayloadHash(ContentHash.sha256(mapper.writeValueAsString(candidate)));
        } catch (Exception ex) {
            throw new IllegalStateException("候选哈希计算失败", ex);
        }
        row.setQualityScore(validation.score);
        row.setCreatedAt(System.currentTimeMillis());
        try {
            row.setOriginalJson(mapper.writeValueAsString(original));
            row.setCandidateJson(mapper.writeValueAsString(candidate));
            row.setReportJson(mapper.writeValueAsString(report));
        } catch (Exception ex) {
            throw new IllegalStateException("候选稿序列化失败", ex);
        }
        return candidates.save(row);
    }
}
