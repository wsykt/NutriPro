package com.health.service;

import com.health.dto.AddMealRequest;
import com.health.util.BusinessException;
import com.health.util.ErrorCode;
import org.springframework.dao.DataAccessException;
import org.springframework.dao.OptimisticLockingFailureException;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/**
 * 一餐修改/删除的并发控制与幂等编排（docs/221，2026-11-14）。
 *
 * <p>为什么单独一层：{@link DietService} 里是纯业务（版本号比对、整餐替换），
 * 幂等认领必须<b>在业务事务之前</b>独立提交，失败后再补偿释放；把它塞进
 * {@code @Transactional} 方法里会变成"认领和业务一起提交"，并发请求互相看不见。</p>
 *
 * <p>与写回幂等的关系统一：复用 {@link ToolWriteIdempotencyStore}，同一张表、
 * 同一套语义——同 token + 同内容回放首次结果，同 token + 不同内容 409，
 * 业务失败释放认领不缓存失败。区别只是通道名：写回用 {@code diet-add}，
 * 修改用 {@code diet-meal-update}，删除用 {@code diet-meal-delete}，
 * 三者互不串味。</p>
 */
@Service
public class DietMealWriteService {

    private static final int MAX_TOKEN_LENGTH = 64;
    private static final String MSG_MEAL_CHANGED = "这一餐已被修改，请刷新后重试";
    private static final String MSG_BUSY = "同一操作正在处理中，请稍后重试";

    private final DietService dietService;
    private final ToolWriteIdempotencyStore idempotencyStore;
    private final TransactionTemplate transactionTemplate;

    public DietMealWriteService(DietService dietService,
                                ToolWriteIdempotencyStore idempotencyStore,
                                PlatformTransactionManager transactionManager) {
        this.dietService = dietService;
        this.idempotencyStore = idempotencyStore;
        this.transactionTemplate = new TransactionTemplate(transactionManager);
    }

    /**
     * 修改一餐：先认领幂等令牌，再在事务里做版本号校验 + 整餐替换 + 标记成功。
     *
     * @return 更新后的快照（重试时回放首次成功结果）；餐次不存在/无权限返回 null
     */
    public Map<String, Object> updateMeal(Integer operateAs, Integer mealId, AddMealRequest request) {
        String token = normalizeToken(request == null ? null : request.getClientToken());
        if (token == null) {
            // 旧客户端没带令牌：仍做版本号校验与事务写入，只是没有重试去重
            return runUpdate(operateAs, mealId, request);
        }

        String contentHash = ToolWriteIdempotencyStore.fingerprint(updateContent(operateAs, mealId, request));
        ToolWriteIdempotencyStore.Claim claim = claimOrFail(operateAs, ToolWriteIdempotencyStore.CONNECTOR_DIET_MEAL_UPDATE,
                token, contentHash);
        if (claim.isDone()) {
            return replay(claim.data());
        }
        if (claim.isConflict()) {
            throw BusinessException.idempotencyConflict("这次提交与上次内容不一致，未做任何修改");
        }
        if (claim.isBusy()) {
            throw busy();
        }

        boolean acquired = false;
        try {
            final String claimId = claim.claimId();
            Map<String, Object> result = transactionTemplate.execute(status -> {
                Map<String, Object> snapshot = dietService.updateMeal(operateAs, mealId, request);
                if (snapshot == null) {
                    // 回滚当前事务（虽然还没写），让下面的补偿释放认领
                    throw new MealNotFound();
                }
                idempotencyStore.markSuccess(operateAs, ToolWriteIdempotencyStore.CONNECTOR_DIET_MEAL_UPDATE,
                        token, claimId, snapshot);
                return snapshot;
            });
            acquired = true;
            return result;
        } catch (MealNotFound e) {
            return null;
        } catch (RuntimeException e) {
            throw translate(e);
        } finally {
            if (!acquired) {
                // 失败不缓存：删掉自己的认领行，同一 token 可以立刻带着修正后的内容重试
                idempotencyStore.release(operateAs, ToolWriteIdempotencyStore.CONNECTOR_DIET_MEAL_UPDATE,
                        token, claim.claimId());
            }
        }
    }

    /**
     * 删除一餐：同样先认领，再在事务里校验版本号并级联删除。
     *
     * @return {@code {deleted:true, revision:被删除行删除前的版本号}}（重试时回放首次结果）；
     *         餐次不存在/无权限返回 null
     */
    public Map<String, Object> deleteMeal(Integer operateAs, Integer mealId, Long expectedRevision, String clientToken) {
        String token = normalizeToken(clientToken);
        if (token == null) {
            try {
                return deleteResult(dietService.deleteMeal(operateAs, mealId, expectedRevision));
            } catch (RuntimeException e) {
                throw translate(e);
            }
        }

        String contentHash = ToolWriteIdempotencyStore.fingerprint(deleteContent(operateAs, mealId));
        ToolWriteIdempotencyStore.Claim claim = claimOrFail(operateAs, ToolWriteIdempotencyStore.CONNECTOR_DIET_MEAL_DELETE,
                token, contentHash);
        if (claim.isDone()) {
            return replay(claim.data());
        }
        if (claim.isConflict()) {
            throw BusinessException.idempotencyConflict("这次删除与上次内容不一致，未做任何修改");
        }
        if (claim.isBusy()) {
            throw busy();
        }

        boolean acquired = false;
        try {
            final String claimId = claim.claimId();
            Map<String, Object> result = transactionTemplate.execute(status -> {
                Map<String, Object> deleted = deleteResult(
                        dietService.deleteMeal(operateAs, mealId, expectedRevision));
                if (deleted == null) {
                    throw new MealNotFound();
                }
                idempotencyStore.markSuccess(operateAs, ToolWriteIdempotencyStore.CONNECTOR_DIET_MEAL_DELETE,
                        token, claimId, deleted);
                return deleted;
            });
            acquired = true;
            return result;
        } catch (MealNotFound e) {
            return null;
        } catch (RuntimeException e) {
            throw translate(e);
        } finally {
            if (!acquired) {
                idempotencyStore.release(operateAs, ToolWriteIdempotencyStore.CONNECTOR_DIET_MEAL_DELETE,
                        token, claim.claimId());
            }
        }
    }

    private Map<String, Object> runUpdate(Integer operateAs, Integer mealId, AddMealRequest request) {
        try {
            return transactionTemplate.execute(status -> {
                Map<String, Object> snapshot = dietService.updateMeal(operateAs, mealId, request);
                if (snapshot == null) throw new MealNotFound();
                return snapshot;
            });
        } catch (MealNotFound e) {
            return null;
        } catch (RuntimeException e) {
            throw translate(e);
        }
    }

    /**
     * 回放首次结果：result_json 里的小整数会被反序列化成 Integer，
     * 统一归一为 Long，避免 Java 侧同一个 revision 出现两种数值类型。
     */
    private static Map<String, Object> replay(Map<String, Object> data) {
        Map<String, Object> result = new LinkedHashMap<>(data);
        Object revision = result.get("revision");
        if (revision instanceof Number) {
            result.put("revision", ((Number) revision).longValue());
        }
        return result;
    }

    /** 删除结果统一成 {deleted:true, revision:删除前版本}，首次与回放保持同一形状。 */
    private static Map<String, Object> deleteResult(Long deletedRevision) {
        if (deletedRevision == null) {
            return null;
        }
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("deleted", true);
        result.put("revision", deletedRevision);
        return result;
    }

    private ToolWriteIdempotencyStore.Claim claimOrFail(Integer operateAs, String connector,
                                                        String token, String contentHash) {
        try {
            return idempotencyStore.claim(operateAs, connector, token, contentHash);
        } catch (DataAccessException e) {
            // 认领表不可用时宁可拒绝，也不能在没有幂等保护的情况下写第二次
            throw new BusinessException(HttpStatus.SERVICE_UNAVAILABLE, ErrorCode.RETRY_LATER,
                    "记录服务暂时不可用，本次没有写入，请稍后重试");
        }
    }

    /** 事务提交阶段的版本冲突要翻译成本包的冲突码，而不是通用的候选变更码。 */
    private RuntimeException translate(RuntimeException e) {
        if (e instanceof OptimisticLockingFailureException) {
            return new BusinessException(HttpStatus.CONFLICT, ErrorCode.DIET_MEAL_CHANGED, MSG_MEAL_CHANGED);
        }
        return e;
    }

    private static BusinessException busy() {
        return new BusinessException(HttpStatus.CONFLICT, ErrorCode.RETRY_LATER, MSG_BUSY);
    }

    private static String normalizeToken(String token) {
        if (token == null || token.trim().isEmpty()) return null;
        String trimmed = token.trim();
        if (trimmed.length() > MAX_TOKEN_LENGTH) {
            throw new IllegalArgumentException("幂等令牌过长（最多 " + MAX_TOKEN_LENGTH + " 字符）");
        }
        return trimmed;
    }

    private static Map<String, Object> updateContent(Integer operateAs, Integer mealId, AddMealRequest request) {
        Map<String, Object> canonical = new TreeMap<>();
        canonical.put("userId", operateAs);
        canonical.put("mealId", mealId);
        canonical.put("mealType", request == null ? null : request.getMealType());
        canonical.put("eatDate", request == null ? null : request.getEatDate());
        canonical.put("remark", request == null ? null : request.getRemark());
        List<Map<String, Object>> items = new ArrayList<>();
        if (request != null && request.getItems() != null) {
            for (AddMealRequest.MealItem item : request.getItems()) {
                if (item == null) {
                    items.add(Collections.emptyMap());
                    continue;
                }
                Map<String, Object> one = new LinkedHashMap<>();
                one.put("foodId", item.getFoodId());
                one.put("eatWeight", item.getEatWeight() == null ? null : item.getEatWeight().toPlainString());
                items.add(one);
            }
        }
        canonical.put("items", items);
        return canonical;
    }

    private static Map<String, Object> deleteContent(Integer operateAs, Integer mealId) {
        Map<String, Object> canonical = new TreeMap<>();
        canonical.put("userId", operateAs);
        canonical.put("mealId", mealId);
        return canonical;
    }

    /** 只用于在事务内触发回滚并区分"不存在"，不携带堆栈。 */
    private static final class MealNotFound extends RuntimeException {
        private MealNotFound() {
            super(null, null, false, false);
        }
    }
}
