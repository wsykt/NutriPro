package com.health.service;

import com.health.entity.BodyMetricsHistory;
import com.health.entity.ProfileCorrectionLog;
import com.health.entity.User;
import com.health.repository.BodyMetricsHistoryRepository;
import com.health.repository.ProfileCorrectionLogRepository;
import com.health.repository.UserRepository;
import com.health.util.NutritionCalculator;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;

/**
 * 用户档案更正落库（docs/228）。
 *
 * <p>职责边界：只接受<b>用户在对话中明确陈述</b>的低风险数值字段，
 * 把"本轮生效的更正"写成档案事实，并留下可追溯的变更记录。</p>
 *
 * <ul>
 *     <li><b>会写</b>：weight_kg / height_cm / age，且值来自用户原话、未做单位换算；</li>
 *     <li><b>绝不写</b>：过敏原、疾病、忌口等高风险字段；模型推断值、单位换算值、默认值；
 *     与本轮原话无关的"看起来合理"的补全。</li>
 * </ul>
 *
 * <p>覆盖规则：新值覆盖旧值，但旧值写入 {@link ProfileCorrectionLog#getOldValue()}，
 * 不静默丢弃。写入 user 与当日 body_metrics_history 在同一事务内完成，
 * 避免出现"档案新、当天 BMR 仍按旧体重算"的分裂状态。</p>
 */
@Slf4j
@Service
public class ProfileCorrectionService {

    /** 对话里允许自动落库的字段白名单（低风险、数值型、可逆）。 */
    private static final Set<String> WRITABLE_FIELDS =
            new HashSet<>(Arrays.asList("weight_kg", "height_cm", "age"));

    private static final double MIN_WEIGHT_KG = 20.0;
    private static final double MAX_WEIGHT_KG = 300.0;
    private static final double MIN_HEIGHT_CM = 80.0;
    private static final double MAX_HEIGHT_CM = 250.0;
    private static final int MIN_AGE = 1;
    private static final int MAX_AGE = 120;

    /** 单次请求最多接受的更正条数（三个白名单字段各一条）。 */
    public static final int MAX_CORRECTIONS = WRITABLE_FIELDS.size();
    /** 来源原话长度上限。 */
    public static final int MAX_SOURCE_TEXT = 200;
    /** 会话 id / 轮次标识长度上限。 */
    public static final int MAX_CONVERSATION_ID = 64;
    public static final int MAX_TURN_REF = 96;
    public static final int MAX_TRACE_ID = 64;

    private final UserRepository userRepository;
    private final BodyMetricsHistoryRepository historyRepository;
    private final ProfileCorrectionLogRepository correctionLogRepository;

    public ProfileCorrectionService(UserRepository userRepository,
                                    BodyMetricsHistoryRepository historyRepository,
                                    ProfileCorrectionLogRepository correctionLogRepository) {
        this.userRepository = userRepository;
        this.historyRepository = historyRepository;
        this.correctionLogRepository = correctionLogRepository;
    }

    /**
     * 应用一组用户明确陈述的档案更正。
     *
     * @param userId        档案归属人
     * @param actorId       发起人（目前必须等于 userId）
     * @param corrections   [{field, value}]，字段必须在白名单内
     * @param sourceText    用户本轮原话（用于留痕）
     * @param conversationId 产生更正的会话
     * @param turnRef       产生更正的轮次（conversation#trace）
     * @param traceId       链路 id
     */
    @Transactional
    public Map<String, Object> apply(Integer userId, Integer actorId,
                                     List<Map<String, Object>> corrections,
                                     String sourceText, String conversationId,
                                     String turnRef, String traceId) {
        User user = userRepository.findById(userId)
                .orElseThrow(() -> new IllegalArgumentException("用户不存在"));

        List<Map<String, Object>> changed = new ArrayList<>();
        List<Map<String, Object>> unchanged = new ArrayList<>();
        List<Map<String, Object>> deduplicated = new ArrayList<>();
        List<Map<String, Object>> rejected = new ArrayList<>();
        Map<String, Object> effective = new LinkedHashMap<>();

        for (Map<String, Object> item : corrections) {
            String field = item.get("field") == null ? "" : String.valueOf(item.get("field")).trim();
            Object rawValue = item.get("value");

            if (!WRITABLE_FIELDS.contains(field)) {
                rejected.add(reject(field, rawValue, "PROFILE_FIELD_NOT_WRITABLE",
                        "该字段不允许在对话中自动写入"));
                continue;
            }

            ParsedValue parsed = parse(field, rawValue);
            if (parsed.error != null) {
                rejected.add(reject(field, rawValue, "INVALID_PROFILE_VALUE", parsed.error));
                continue;
            }

            String newValue = parsed.display;
            String oldValue = currentValue(user, field);
            if (sameNumber(oldValue, newValue)) {
                unchanged.add(entry(field, oldValue, newValue));
                effective.put(field, parsed.stored);
                continue;
            }

            // 同一轮次同字段同值的重放：不重复写、不重复留痕
            if (turnRef != null && !turnRef.isEmpty()
                    && correctionLogRepository.existsByUserIdAndTurnRefAndFieldAndNewValue(
                    userId, turnRef, field, newValue)) {
                deduplicated.add(entry(field, oldValue, newValue));
                effective.put(field, parsed.stored);
                continue;
            }

            // 先留痕再改值：即使后续保存失败，事务回滚也不会留下"改了但没记"的状态
            ProfileCorrectionLog logRow = new ProfileCorrectionLog();
            logRow.setUserId(userId);
            logRow.setActorId(actorId);
            logRow.setField(field);
            logRow.setOldValue(oldValue);
            logRow.setNewValue(newValue);
            logRow.setSourceText(truncate(sourceText, MAX_SOURCE_TEXT));
            logRow.setSourceChannel("chat");
            logRow.setConversationId(truncate(conversationId, MAX_CONVERSATION_ID));
            logRow.setTurnRef(truncate(turnRef, MAX_TURN_REF));
            logRow.setTraceId(truncate(traceId, MAX_TRACE_ID));
            logRow.setCreatedAt(LocalDateTime.now().format(DateTimeFormatter.ISO_LOCAL_DATE_TIME));
            correctionLogRepository.save(logRow);

            applyValue(user, field, parsed.stored);
            changed.add(entry(field, oldValue, newValue));
            effective.put(field, parsed.stored);
        }

        boolean snapshotUpdated = false;
        if (!changed.isEmpty()) {
            userRepository.save(user);
            snapshotUpdated = refreshTodaySnapshot(user);
        }

        Map<String, Object> result = new LinkedHashMap<>();
        result.put("changed", changed);
        result.put("unchanged", unchanged);
        result.put("deduplicated", deduplicated);
        result.put("rejected", rejected);
        result.put("effective", effective);
        result.put("snapshot_updated", snapshotUpdated);
        log.info("档案更正落库: userId={} actorId={} changed={} rejected={} turn={}",
                userId, actorId, changed.size(), rejected.size(), turnRef);
        return result;
    }

    /** 把已更正的档案值同步到"今天"的体测快照，避免同日 BMR 用旧体重。 */
    private boolean refreshTodaySnapshot(User user) {
        String today = LocalDate.now().format(DateTimeFormatter.ISO_LOCAL_DATE);
        Optional<BodyMetricsHistory> existing =
                historyRepository.findByUserIdAndRecordDate(user.getUserId(), today);
        BodyMetricsHistory history = existing.orElseGet(BodyMetricsHistory::new);
        history.setUserId(user.getUserId());
        history.setRecordDate(today);
        history.setHeight(user.getHeight());
        history.setWeight(user.getWeight());
        history.setAge(user.getAge());
        history.setCrowdType(user.getCrowdType());
        history.setBmr(NutritionCalculator.calculateBMR(
                user.getWeight(), user.getHeight(), user.getAge(), user.getGender()));
        historyRepository.save(history);
        return true;
    }

    private static String currentValue(User user, String field) {
        switch (field) {
            case "weight_kg":
                return user.getWeight() == null ? null : plain(user.getWeight());
            case "height_cm":
                return user.getHeight() == null ? null : plain(user.getHeight());
            case "age":
                return user.getAge() == null ? null : String.valueOf(user.getAge());
            default:
                return null;
        }
    }

    private static void applyValue(User user, String field, Object value) {
        switch (field) {
            case "weight_kg":
                user.setWeight((Double) value);
                break;
            case "height_cm":
                user.setHeight((Double) value);
                break;
            case "age":
                user.setAge((Integer) value);
                break;
            default:
                break;
        }
    }

    /** 解析并校验；display 为落库字符串，stored 为实体需要的类型。 */
    private static ParsedValue parse(String field, Object raw) {
        String text = raw == null ? "" : String.valueOf(raw).trim();
        if (text.isEmpty()) {
            return ParsedValue.error("值不能为空");
        }
        BigDecimal number;
        try {
            number = new BigDecimal(text);
        } catch (NumberFormatException e) {
            return ParsedValue.error("不是合法数字");
        }
        if ("age".equals(field)) {
            int age;
            try {
                age = number.intValueExact();
            } catch (ArithmeticException e) {
                return ParsedValue.error("年龄必须为整数");
            }
            if (age < MIN_AGE || age > MAX_AGE) {
                return ParsedValue.error("年龄超出合理范围");
            }
            return ParsedValue.ok(String.valueOf(age), age);
        }
        double value = number.doubleValue();
        if (Double.isNaN(value) || Double.isInfinite(value)) {
            return ParsedValue.error("不是合法数字");
        }
        if ("weight_kg".equals(field)) {
            if (value < MIN_WEIGHT_KG || value > MAX_WEIGHT_KG) {
                return ParsedValue.error("体重超出合理范围");
            }
        } else if ("height_cm".equals(field)) {
            if (value < MIN_HEIGHT_CM || value > MAX_HEIGHT_CM) {
                return ParsedValue.error("身高超出合理范围");
            }
        }
        return ParsedValue.ok(plain(value), value);
    }

    private static boolean sameNumber(String oldValue, String newValue) {
        if (oldValue == null || newValue == null) {
            return false;
        }
        try {
            return new BigDecimal(oldValue).compareTo(new BigDecimal(newValue)) == 0;
        } catch (NumberFormatException e) {
            return oldValue.equals(newValue);
        }
    }

    private static String plain(double value) {
        return BigDecimal.valueOf(value).stripTrailingZeros().toPlainString();
    }

    private static String truncate(String value, int max) {
        if (value == null) {
            return null;
        }
        String trimmed = value.trim();
        return trimmed.length() <= max ? trimmed : trimmed.substring(0, max);
    }

    private static Map<String, Object> entry(String field, String oldValue, String newValue) {
        Map<String, Object> one = new LinkedHashMap<>();
        one.put("field", field);
        one.put("old", oldValue);
        one.put("new", newValue);
        return one;
    }

    private static Map<String, Object> reject(String field, Object value, String code, String reason) {
        Map<String, Object> one = new LinkedHashMap<>();
        one.put("field", field);
        one.put("value", value);
        one.put("code", code);
        one.put("reason", reason);
        return one;
    }

    private static final class ParsedValue {
        final String display;
        final Object stored;
        final String error;

        private ParsedValue(String display, Object stored, String error) {
            this.display = display;
            this.stored = stored;
            this.error = error;
        }

        static ParsedValue ok(String display, Object stored) {
            return new ParsedValue(display, stored, null);
        }

        static ParsedValue error(String message) {
            return new ParsedValue(null, null, message);
        }
    }
}
