package com.health.util;

import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import java.util.Arrays;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * 正文图表食物引用解析（docs/351）。
 *
 * <p>这是人工编辑 / 回滚两条路径唯一的"从正文里读食物引用"入口，
 * 解析错一寸，门禁就漏一片或多拦一片。钉住四类边界：
 * 食物图表要取到 id、非食物图表不能误伤、声明了食物数据却给不出 id 要报、
 * 没闭合的块不当图表处理。</p>
 */
class ChartFoodRefsTest {

    private static String block(String body) {
        return "正文开头\n```chart\n" + body + "\n```\n正文结尾";
    }

    @Test
    @DisplayName("food_ids 逗号分隔 → 取出全部 ID，重复的只留一次")
    void readsCommaSeparatedIds() {
        ChartFoodRefs.Scan scan = ChartFoodRefs.scan(block(
                "type: bar\ntitle: 蛋白质对比\nunit: g\nbasis: 每100克可食部\n"
                        + "source: 食物数据库\ndataset_id: food-dataset:abc\nfood_ids: 358, 287,358\n"
                        + "菠菜 | 2.6\n米饭 | 2.6"));

        assertEquals(Arrays.asList(358, 287), scan.getFoodIds());
        assertTrue(scan.getUnverifiable().isEmpty(), scan.getUnverifiable().toString());
    }

    @Test
    @DisplayName("全角冒号、全角逗号也认（模型两种都会写）")
    void acceptsFullWidthPunctuation() {
        ChartFoodRefs.Scan scan = ChartFoodRefs.scan(block(
                "type：bar\nbasis：每100克可食部\nfood_ids：12，34\nA | 1\nB | 2"));

        assertEquals(Arrays.asList(12, 34), scan.getFoodIds());
        assertTrue(scan.getUnverifiable().isEmpty(), scan.getUnverifiable().toString());
    }

    @Test
    @DisplayName("没有食物迹象的图表（每日推荐量）→ 不取 ID，也不报错")
    void ignoresNonFoodChart() {
        ChartFoodRefs.Scan scan = ChartFoodRefs.scan(block(
                "type: range\ntitle: 每日蛋白质推荐量\nunit: g\nbasis: 每日\n"
                        + "source: 中国居民膳食指南2022\n成年男性 | 55 | 65\n成年女性 | 45 | 55"));

        assertTrue(scan.getFoodIds().isEmpty());
        assertTrue(scan.getUnverifiable().isEmpty(), scan.getUnverifiable().toString());
    }

    @Test
    @DisplayName("声明 food-dataset 或每100克口径，却没有 food_ids → 报无法核对")
    void foodChartWithoutIdsIsUnverifiable() {
        ChartFoodRefs.Scan byDataset = ChartFoodRefs.scan(block(
                "type: bar\nunit: g\nsource: 食物数据库\ndataset_id: food-dataset:abc\n菠菜 | 2.6"));
        assertTrue(byDataset.getFoodIds().isEmpty());
        assertEquals(1, byDataset.getUnverifiable().size());
        assertTrue(byDataset.getUnverifiable().get(0).contains("没有 food_ids"));

        ChartFoodRefs.Scan byBasis = ChartFoodRefs.scan(block(
                "type: bar\nunit: g\nbasis: 每100克可食部\nsource: 食物成分表\n菠菜 | 2.6"));
        assertEquals(1, byBasis.getUnverifiable().size());
    }

    @Test
    @DisplayName("food_ids 内容解析不了 → 报具体哪一张图、哪一个 token")
    void brokenFoodIdsAreReported() {
        ChartFoodRefs.Scan scan = ChartFoodRefs.scan(block(
                "type: bar\nbasis: 每100克可食部\nfood_ids: 358, 待补\nA | 1\nB | 2"));

        assertEquals(1, scan.getUnverifiable().size());
        assertTrue(scan.getUnverifiable().get(0).contains("待补"), scan.getUnverifiable().toString());
    }

    @Test
    @DisplayName("food_ids 声明了但为空 → 报无法核对，不当成没有引用")
    void emptyFoodIdsIsUnverifiable() {
        ChartFoodRefs.Scan scan = ChartFoodRefs.scan(block(
                "type: bar\nbasis: 每100克可食部\nfood_ids:   \nA | 1\nB | 2"));

        assertEquals(1, scan.getUnverifiable().size());
        assertTrue(scan.getUnverifiable().get(0).contains("为空"));
    }

    @Test
    @DisplayName("没闭合的 ```chart 不是图表块 → 忽略（读者看到的是代码块，不是图）")
    void unclosedFenceIsIgnored() {
        ChartFoodRefs.Scan scan = ChartFoodRefs.scan("正文\n```chart\ntype: bar\nfood_ids: 358\n菠菜 | 2.6\n");

        assertTrue(scan.getFoodIds().isEmpty());
        assertTrue(scan.getUnverifiable().isEmpty());
    }

    @Test
    @DisplayName("多张图：ID 合并去重，坏块单独报")
    void multipleBlocksAreScanned() {
        String content = block("type: bar\nbasis: 每100克可食部\nfood_ids: 358\nA | 1\nB | 2")
                + "\n中间段落\n"
                + block("type: bar\nsource: 食物数据库\ndataset_id: food-dataset:x\nC | 1");

        ChartFoodRefs.Scan scan = ChartFoodRefs.scan(content);

        assertEquals(Arrays.asList(358), scan.getFoodIds());
        assertEquals(1, scan.getUnverifiable().size());
        assertTrue(scan.getUnverifiable().get(0).startsWith("第2张图"), scan.getUnverifiable().toString());
    }

    @Test
    @DisplayName("null / 空正文 → 空结果（不抛异常）")
    void nullContentIsEmpty() {
        assertTrue(ChartFoodRefs.scan(null).getFoodIds().isEmpty());
        assertTrue(ChartFoodRefs.scan("   ").getUnverifiable().isEmpty());
    }
}
