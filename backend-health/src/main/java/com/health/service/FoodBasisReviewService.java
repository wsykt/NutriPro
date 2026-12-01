package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.dto.FoodBasisReviewRequest;
import com.health.entity.Food;
import com.health.entity.FoodBasisAudit;
import com.health.repository.FoodBasisAuditRepository;
import com.health.repository.FoodRepository;
import com.health.util.BusinessException;
import com.health.util.ErrorCode;
import com.health.util.FoodBasisGate;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DataAccessException;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collection;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * 食物口径审核状态迁移（docs/354 A、docs/355）。
 *
 * <p>这是 {@code basis_review_status} 的<b>唯一写入口</b>。反例说明为什么必须收口：
 * 如果继续用 {@code updateFood} 的自由字段拷贝放开这一列，"改分类"就能顺手把记录
 * 标成已确认，审核意见、来源版本、数值范围全都无从追溯。</p>
 *
 * <p>三条硬规则：</p>
 * <ol>
 *   <li><b>状态迁移用 CAS</b>：旧状态进 WHERE，由数据库判定；并发被改返回稳定错误码
 *       {@link ErrorCode#FOOD_BASIS_STATE_CONFLICT}，不覆盖别人的操作。</li>
 *   <li><b>重复请求不改状态、不重复记审计</b>：目标状态已经成立时直接返回当前记录。</li>
 *   <li><b>状态与审计同事务</b>：审计写不进去就整笔回滚，返回
 *       {@link ErrorCode#FOOD_BASIS_AUDIT_FAILED}，绝不出现"状态变了但没有留痕"。</li>
 * </ol>
 */
@Service
public class FoodBasisReviewService {

    private static final Logger log = LoggerFactory.getLogger(FoodBasisReviewService.class);

    static final String PENDING = "pending";
    static final String RETRACTED = "retracted";
    static final String CONFIRMED = FoodBasisGate.CONFIRMED;

    static final String ACTION_CONFIRM = "CONFIRM";
    static final String ACTION_RETRACT = "RETRACT";
    static final String ACTION_INVALIDATE = "INVALIDATE";

    /** 允许被"数值范围"覆盖的字段。与新规则无关的文本字段不得借机混入。 */
    static final Set<String> NUMERIC_FIELDS = Collections.unmodifiableSet(new LinkedHashSet<>(Arrays.asList(
            "calorie", "protein", "fat", "carb", "dietFiber", "giValue", "calcium", "dha", "folicAcid")));

    private final FoodRepository foods;
    private final FoodBasisAuditRepository audits;
    private final ObjectMapper mapper;

    public FoodBasisReviewService(FoodRepository foods, FoodBasisAuditRepository audits, ObjectMapper mapper) {
        this.foods = foods;
        this.audits = audits;
        this.mapper = mapper;
    }

    // ---------------------------------------------------------------- 确认

    @Transactional
    public Food confirm(Integer foodId, FoodBasisReviewRequest request,
                        Integer operatorId, String operatorName, String requestId) {
        Food food = requireFood(foodId);
        String current = FoodBasisGate.normalize(food.getBasisReviewStatus());
        requireReason(request == null ? null : request.reason);
        if (CONFIRMED.equals(current)) {
            // 重复提交：目标状态已成立。不改状态、不再记一条审计。
            return food;
        }
        requireExpectedStatus(current, request == null ? null : request.expectedCurrentStatus);
        if (!PENDING.equals(current) && !RETRACTED.equals(current)) {
            throw stateConflict("当前口径状态为 " + describe(current) + "，不允许确认；请先在来源侧补齐或撤回后重新审核");
        }
        validateEvidence(food, request == null ? null : request.evidence);

        FoodBasisReviewRequest.Evidence evidence = request.evidence;
        int affected = foods.casConfirmBasisReview(foodId, current == null ? "" : current,
                trim(evidence.basis.foodState), trim(evidence.basis.preparationMethod),
                new BigDecimal("100"), 1, trim(evidence.sourceVersion));
        if (affected != 1) {
            throw stateConflict("记录的口径状态已被他人修改，请刷新后重试");
        }

        FoodBasisAudit audit = baseAudit(foodId, ACTION_CONFIRM, current, CONFIRMED,
                trim(request.reason), trim(evidence.sourceVersion), trim(evidence.locator),
                operatorId, operatorName, requestId);
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("numericRange", evidence.numericRange);
        payload.put("basis", evidence.basis);
        payload.put("recordValues", numericSnapshot(food));
        audit.setEvidenceJson(writeJson(payload));
        saveAudit(audit);

        log.info("食物口径确认: foodId={}, from={}, operator={}", foodId, current, operatorName);
        return requireFood(foodId);
    }

    // ---------------------------------------------------------------- 撤回

    @Transactional
    public Food retract(Integer foodId, FoodBasisReviewRequest request,
                        Integer operatorId, String operatorName, String requestId) {
        Food food = requireFood(foodId);
        String current = FoodBasisGate.normalize(food.getBasisReviewStatus());
        requireReason(request == null ? null : request.reason);
        if (RETRACTED.equals(current)) {
            return food; // 重复撤回：不再记审计
        }
        requireExpectedStatus(current, request == null ? null : request.expectedCurrentStatus);
        if (!CONFIRMED.equals(current)) {
            throw stateConflict("只有已确认（confirmed）的记录可以撤回，当前为 " + describe(current));
        }
        int affected = foods.casRetractBasisReview(foodId, CONFIRMED);
        if (affected != 1) {
            throw stateConflict("记录的口径状态已被他人修改，请刷新后重试");
        }

        FoodBasisAudit audit = baseAudit(foodId, ACTION_RETRACT, current, RETRACTED,
                trim(request.reason), trim(food.getSourceVersion()), null,
                operatorId, operatorName, requestId);
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("basis", basisSnapshot(food));
        payload.put("recordValues", numericSnapshot(food));
        audit.setEvidenceJson(writeJson(payload));
        saveAudit(audit);

        log.info("食物口径撤回: foodId={}, operator={}", foodId, operatorName);
        return requireFood(foodId);
    }

    // -------------------------------------------------- 通用编辑导致确认失效

    /**
     * 来源或关键数值被改动后，既有确认立即失效（confirmed → pending）。
     *
     * <p>由 {@code FoodService.updateFood} 在同一事务里调用。只做状态迁移与审计，
     * 不碰数值字段本身 —— 数值怎么写是编辑路径的事，这里只保证"改过的数据不再算已审"。</p>
     *
     * @param changedFields 已确认发生变化的关键字段（用于审计与文案）
     * @return 是否真的发生了失效迁移
     */
    @Transactional
    public boolean invalidateIfConfirmed(Food food, Collection<String> changedFields,
                                         Integer operatorId, String operatorName) {
        if (food == null || food.getFoodId() == null) return false;
        if (!CONFIRMED.equals(FoodBasisGate.normalize(food.getBasisReviewStatus()))) return false;
        int affected = foods.casInvalidateBasisReview(food.getFoodId());
        if (affected != 1) {
            // 读到的 confirmed 在 CAS 之前已被别人改掉（例如刚被撤回），不需要再失效一次。
            return false;
        }
        List<String> fields = new ArrayList<>(changedFields == null ? Collections.<String>emptyList() : changedFields);
        String reason = "来源或关键数值变更（" + String.join("、", fields) + "），既有口径确认失效";
        FoodBasisAudit audit = baseAudit(food.getFoodId(), ACTION_INVALIDATE, CONFIRMED, PENDING,
                reason, trim(food.getSourceVersion()), null, operatorId, operatorName, null);
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("changedFields", fields);
        payload.put("recordValues", numericSnapshot(food));
        audit.setEvidenceJson(writeJson(payload));
        saveAudit(audit);
        log.info("食物口径确认失效: foodId={}, fields={}, operator={}", food.getFoodId(), fields, operatorName);
        return true;
    }

    // ---------------------------------------------------------------- 内部

    private Food requireFood(Integer foodId) {
        return foods.findById(foodId).orElseThrow(() -> BusinessException.notFound("食物不存在"));
    }

    private static void requireReason(String reason) {
        if (trim(reason) == null) {
            throw new BusinessException(HttpStatus.BAD_REQUEST, ErrorCode.FOOD_BASIS_REASON_REQUIRED,
                    "请填写本次操作的原因（将写入审计，不可为空）");
        }
        if (reason.trim().length() > 500) {
            throw new BusinessException(HttpStatus.BAD_REQUEST, ErrorCode.FOOD_BASIS_REASON_REQUIRED,
                    "原因最多 500 字");
        }
    }

    private static void requireExpectedStatus(String current, String expected) {
        if (expected == null) return;
        String normalized = FoodBasisGate.normalize(expected);
        if (!equalsNullSafe(current, normalized)) {
            throw stateConflict("记录当前口径状态为 " + describe(current) + "，与请求预期 "
                    + describe(normalized) + " 不一致，请刷新后重试");
        }
    }

    private static void validateEvidence(Food food, FoodBasisReviewRequest.Evidence evidence) {
        if (evidence == null) {
            throw evidenceRequired("确认必须绑定审核员确认的证据（来源版本、定位、数值范围、口径）");
        }
        String sourceVersion = trim(evidence.sourceVersion);
        String locator = trim(evidence.locator);
        if (sourceVersion == null || locator == null) {
            throw evidenceRequired("来源版本与可追溯定位都不能为空");
        }
        String registeredSource = trim(food.getSourceVersion());
        if (registeredSource != null && !registeredSource.equals(sourceVersion)) {
            throw evidenceMismatch("来源版本与记录已登记的版本不一致（记录 " + registeredSource
                    + "，请求 " + sourceVersion + "），请先核实来源");
        }
        if (evidence.numericRange == null || evidence.numericRange.isEmpty()) {
            throw evidenceRequired("请给出至少一项关键数值范围（字段 → [min,max]）");
        }
        for (Map.Entry<String, FoodBasisReviewRequest.NumericRange> entry : evidence.numericRange.entrySet()) {
            String field = entry.getKey();
            FoodBasisReviewRequest.NumericRange range = entry.getValue();
            if (field == null || !NUMERIC_FIELDS.contains(field)) {
                throw evidenceMismatch("不支持对字段 " + field + " 做数值范围核对");
            }
            if (range == null || range.min == null || range.max == null) {
                throw evidenceRequired("字段 " + field + " 的数值范围缺少 min/max");
            }
            if (range.min.compareTo(range.max) > 0) {
                throw evidenceMismatch("字段 " + field + " 的数值范围 min 大于 max");
            }
            BigDecimal actual = numericValue(food, field);
            if (actual == null) {
                throw evidenceMismatch("记录缺少字段 " + field + " 的数值，无法用范围核对");
            }
            if (actual.compareTo(range.min) < 0 || actual.compareTo(range.max) > 0) {
                throw evidenceMismatch("记录中 " + field + " 的实际值 " + actual.stripTrailingZeros().toPlainString()
                        + " 不在声明的范围 [" + range.min.stripTrailingZeros().toPlainString() + ", "
                        + range.max.stripTrailingZeros().toPlainString() + "] 内");
            }
        }
        FoodBasisReviewRequest.Basis basis = evidence.basis;
        if (basis == null) {
            throw evidenceRequired("缺少口径（生熟、加工、可食部、单位、分母）");
        }
        if (trim(basis.foodState) == null || trim(basis.preparationMethod) == null) {
            throw evidenceRequired("口径必须写清生熟状态与加工方式");
        }
        if (!Boolean.TRUE.equals(basis.edibleBasis)) {
            throw evidenceMismatch("口径必须是可食部（edibleBasis=true）");
        }
        String unit = trim(basis.unit);
        if (unit == null || !("g".equalsIgnoreCase(unit) || "克".equals(unit))) {
            throw evidenceMismatch("单位只接受克（g），收到 " + basis.unit);
        }
        String denominator = trim(basis.denominator);
        if (denominator == null
                || !("每100克".equals(denominator) || "每100克可食部".equals(denominator))) {
            throw evidenceMismatch("分母只接受「每100克」或「每100克可食部」，收到 " + basis.denominator);
        }
    }

    private FoodBasisAudit baseAudit(Integer foodId, String action, String from, String to,
                                     String reason, String evidenceVersion, String evidenceLocator,
                                     Integer operatorId, String operatorName, String requestId) {
        FoodBasisAudit audit = new FoodBasisAudit();
        audit.setFoodId(foodId);
        audit.setAction(action);
        audit.setFromStatus(from);
        audit.setToStatus(to);
        audit.setReason(reason);
        audit.setEvidenceVersion(evidenceVersion);
        audit.setEvidenceLocator(evidenceLocator);
        audit.setOperatorId(operatorId);
        audit.setOperatorName(operatorName);
        audit.setRequestId(trim(requestId));
        return audit;
    }

    /**
     * 审计必须与状态同事务落库：写不进去就整笔回滚。
     *
     * <p>用 {@code saveAndFlush} 而不是等提交，是为了在方法返回前就暴露写失败，
     * 从而给出稳定错误码 {@link ErrorCode#FOOD_BASIS_AUDIT_FAILED}；等到提交时才
     * 失败的话，调用方只能看到通用的 500。</p>
     */
    private void saveAudit(FoodBasisAudit audit) {
        try {
            audits.saveAndFlush(audit);
        } catch (DataAccessException e) {
            log.error("口径审计写入失败，回滚本次状态迁移: foodId={}, action={}",
                    audit.getFoodId(), audit.getAction(), e);
            throw new BusinessException(HttpStatus.INTERNAL_SERVER_ERROR, ErrorCode.FOOD_BASIS_AUDIT_FAILED,
                    "口径审计写入失败，本次状态变更已回滚");
        }
    }

    private String writeJson(Object value) {
        try {
            return mapper.writeValueAsString(value);
        } catch (Exception e) {
            // 序列化失败同样不能留下"状态变了但没有证据"。交给事务回滚。
            throw new BusinessException(HttpStatus.INTERNAL_SERVER_ERROR, ErrorCode.FOOD_BASIS_AUDIT_FAILED,
                    "口径审计证据序列化失败，本次状态变更已回滚");
        }
    }

    private static Map<String, Object> numericSnapshot(Food food) {
        Map<String, Object> values = new LinkedHashMap<>();
        for (String field : NUMERIC_FIELDS) {
            values.put(field, numericValue(food, field));
        }
        return values;
    }

    private static Map<String, Object> basisSnapshot(Food food) {
        Map<String, Object> basis = new LinkedHashMap<>();
        basis.put("foodState", food.getFoodState());
        basis.put("preparationMethod", food.getPreparationMethod());
        basis.put("basisMassG", food.getBasisMassG());
        basis.put("edibleBasis", food.getEdibleBasis());
        basis.put("sourceVersion", food.getSourceVersion());
        return basis;
    }

    static BigDecimal numericValue(Food food, String field) {
        if (food == null || field == null) return null;
        switch (field) {
            case "calorie": return food.getCalorie();
            case "protein": return food.getProtein();
            case "fat": return food.getFat();
            case "carb": return food.getCarb();
            case "dietFiber": return food.getDietFiber();
            case "giValue": return food.getGiValue();
            case "calcium": return food.getCalcium();
            case "dha": return food.getDha();
            case "folicAcid": return food.getFolicAcid();
            default: return null;
        }
    }

    private static BusinessException stateConflict(String message) {
        return new BusinessException(HttpStatus.CONFLICT, ErrorCode.FOOD_BASIS_STATE_CONFLICT, message);
    }

    private static BusinessException evidenceRequired(String message) {
        return new BusinessException(HttpStatus.BAD_REQUEST, ErrorCode.FOOD_BASIS_EVIDENCE_REQUIRED, message);
    }

    private static BusinessException evidenceMismatch(String message) {
        return new BusinessException(HttpStatus.CONFLICT, ErrorCode.FOOD_BASIS_EVIDENCE_MISMATCH, message);
    }

    private static String describe(String status) {
        return status == null ? "（空）" : status;
    }

    private static String trim(String value) {
        if (value == null) return null;
        String trimmed = value.trim();
        return trimmed.isEmpty() ? null : trimmed;
    }

    private static boolean equalsNullSafe(String a, String b) {
        return a == null ? b == null : a.equals(b);
    }
}
