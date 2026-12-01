package com.health.util;

import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 从文章正文（markdown）里取出「图表引用了哪些食物记录」（docs/351）。
 *
 * <p>为什么需要：候选发布链查的是 {@code report.foodDataset.rows[].food_id}，
 * 那是对生成结果的<b>结构化</b>快照；而人工编辑（{@code PUT /api/articles/{id}}）
 * 与回滚（{@code /publications/{id}/rollback}）拿到的是<b>正文文本</b>，
 * 没有 report。要在这两条路径上复用同一道食物门禁，就得先把正文里的食物引用读出来。</p>
 *
 * <p>只做解析，不做判定：能不能用仍由 {@link FoodBasisGate} 回答。
 * 解析口径与 Python 侧 {@code services/chart_lint.py} 的 ```chart 块保持一致
 * （key: value 行、{@code food_ids} 逗号分隔）。</p>
 *
 * <p>三类块的区别：</p>
 * <ul>
 *   <li><b>食物图表</b>：写了 {@code food_ids}，或 {@code dataset_id} 指向 food-dataset，
 *       或口径是「每100…」—— 取出 id 逐个回查；</li>
 *   <li><b>非食物图表</b>（每日推荐量之类）：没有上述任何迹象 —— 跳过，门禁不误伤；</li>
 *   <li><b>声称来自食物数据却给不出 id</b>：按无法核对处理（fail-closed），
 *       由调用方报 {@code FOOD_BASIS_UNVERIFIABLE}。</li>
 * </ul>
 */
public final class ChartFoodRefs {

    /** 与 Python chart_lint.CHART_FENCE 同口径：只认闭合的 ```chart 块。 */
    private static final Pattern FENCE = Pattern.compile("```chart[ \\t]*\\r?\\n(.*?)```", Pattern.DOTALL);

    /** 块内的 key: value 行（全角冒号也认，模型两种都写）。 */
    private static final Pattern KEY_LINE = Pattern.compile("^\\s*([A-Za-z_]+)\\s*[:：]\\s*(.*)$");

    private static final String KEY_FOOD_IDS = "food_ids";
    private static final String KEY_DATASET_ID = "dataset_id";
    private static final String KEY_BASIS = "basis";

    private static final String FOOD_DATASET_PREFIX = "food-dataset:";

    /** 「每100克可食部」及其常见写法（去空白后前缀比）。 */
    private static final String PER_100_PREFIX = "每100";

    private static final Pattern ID_SEPARATOR = Pattern.compile("[,，、\\s]+");
    private static final Pattern POSITIVE_INT = Pattern.compile("\\d+");

    private ChartFoodRefs() {
    }

    /**
     * 扫描一段正文。
     *
     * @param content 正文（可为 null / 空，返回空结果）
     */
    public static Scan scan(String content) {
        Scan scan = new Scan();
        if (content == null || content.trim().isEmpty()) return scan;

        Matcher fence = FENCE.matcher(content);
        int index = 0;
        while (fence.find()) {
            index++;
            Map<String, String> fields = fields(fence.group(1));
            String rawIds = fields.get(KEY_FOOD_IDS);
            String datasetId = fields.get(KEY_DATASET_ID);
            String basis = fields.get(KEY_BASIS);

            boolean foodDataset = datasetId != null
                    && datasetId.trim().toLowerCase(Locale.ROOT).startsWith(FOOD_DATASET_PREFIX);
            boolean per100 = basis != null
                    && basis.replaceAll("\\s+", "").startsWith(PER_100_PREFIX);
            boolean foodBound = rawIds != null || foodDataset || per100;

            if (rawIds != null) {
                String raw = rawIds.trim();
                if (raw.isEmpty()) {
                    scan.unverifiable.add("第" + index + "张图声明了 food_ids 但内容为空");
                    continue;
                }
                List<Integer> parsed = new ArrayList<>();
                boolean broken = false;
                for (String token : ID_SEPARATOR.split(raw)) {
                    if (token.isEmpty()) continue;
                    if (!POSITIVE_INT.matcher(token).matches()) {
                        scan.unverifiable.add("第" + index + "张图的 food_ids 含无法解析的记录 ID：" + token);
                        broken = true;
                        break;
                    }
                    int id = Integer.parseInt(token);
                    if (id <= 0) {
                        scan.unverifiable.add("第" + index + "张图的 food_ids 含非正数记录 ID：" + token);
                        broken = true;
                        break;
                    }
                    parsed.add(id);
                }
                if (broken) continue;
                if (parsed.isEmpty()) {
                    scan.unverifiable.add("第" + index + "张图声明了 food_ids 但内容为空");
                    continue;
                }
                scan.foodIds.addAll(parsed);
            } else if (foodBound) {
                // 声称来自食物数据 / 口径是每100克，却没写 id：核不了就不放行。
                scan.unverifiable.add("第" + index + "张图（"
                        + (foodDataset ? "dataset_id=" + datasetId.trim() : "basis=" + basis.trim())
                        + "）没有 food_ids，无法核对引用的食物记录");
            }
        }
        return scan;
    }

    /** 块内 key: value 行；同名 key 后者覆盖前者（与 Python parse_block 一致）。 */
    private static Map<String, String> fields(String block) {
        Map<String, String> fields = new LinkedHashMap<>();
        for (String line : block.split("\\r?\\n")) {
            Matcher m = KEY_LINE.matcher(line);
            if (!m.matches()) continue;
            fields.put(m.group(1).toLowerCase(Locale.ROOT), m.group(2));
        }
        return fields;
    }

    /** 一次扫描的结果：能核的食物 ID + 核不了的原因（两者都可能为空）。 */
    public static final class Scan {
        private final Set<Integer> foodIds = new LinkedHashSet<>();
        private final List<String> unverifiable = new ArrayList<>();

        public List<Integer> getFoodIds() {
            return Collections.unmodifiableList(new ArrayList<>(foodIds));
        }

        /** 无法核对的原因（已带"第N张图"定位）；非空即为 fail-closed 拒因。 */
        public List<String> getUnverifiable() {
            return Collections.unmodifiableList(unverifiable);
        }
    }
}
