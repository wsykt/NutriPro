package com.health.util;

import com.health.entity.Article;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

/**
 * 内容哈希与版本（T3，2026-10-27）。
 *
 * 这套哈希是「审核失效判定」和「发布 CAS」的地基，口径一旦漂移，
 * 要么该失效的审核不失效（改完内容还能发），要么不该失效的乱失效
 * （读者点个赞就让所有候选过期）。所以把口径逐条钉死。
 *
 * 口径（与 ContentHash 注释一致）：
 *   UTF-8 / 字段固定顺序 / 换行统一 \n / null 与空串区分 / 带 schema 版本 /
 *   **不包含浏览量、点赞等互动指标**
 */
class ContentHashTest {

    private static Article article(String content, String summary) {
        Article a = new Article();
        a.setLengthType("medium");
        a.setContent(content);
        a.setSummary(summary);
        a.setContentMedium(content);
        a.setSummaryMedium(summary);
        return a;
    }

    @Test
    @DisplayName("同样内容 → 同样哈希")
    void sameContentSameHash() {
        assertEquals(ContentHash.of(article("正文", "摘要")), ContentHash.of(article("正文", "摘要")));
    }

    @Test
    @DisplayName("改一个字 → 哈希变化")
    void contentChangeChangesHash() {
        assertNotEquals(ContentHash.of(article("正文", "摘要")), ContentHash.of(article("正文。", "摘要")));
    }

    @Test
    @DisplayName("改摘要 → 哈希变化（摘要也是读者能看到的）")
    void summaryChangeChangesHash() {
        assertNotEquals(ContentHash.of(article("正文", "摘要")), ContentHash.of(article("正文", "新摘要")));
    }

    @Test
    @DisplayName("换行风格不同但内容相同 → 同一哈希（Windows 编辑过的不能算两份）")
    void lineEndingIsNormalized() {
        assertEquals(ContentHash.of(article("第一段\r\n第二段", "s")),
                ContentHash.of(article("第一段\n第二段", "s")));
    }

    @Test
    @DisplayName("null 与空字符串是两件事（字段缺失 ≠ 写了但为空）")
    void nullAndEmptyAreDifferent() {
        assertNotEquals(ContentHash.of(article(null, "s")), ContentHash.of(article("", "s")));
    }

    @Test
    @DisplayName("浏览量、点赞变化**不影响**内容哈希")
    void metricsDoNotAffectHash() {
        Article a = article("正文", "摘要");
        String before = ContentHash.of(a);

        a.setViewsCount(9999);
        a.setLikesCount(888);

        assertEquals(before, ContentHash.of(a),
                "读者一访问就让候选过期是不可接受的（方案明确要求）");
    }

    @Test
    @DisplayName("改篇幅类型 → 哈希变化（同一个 content 字段在不同篇幅下语义不同）")
    void lengthTypeChangeChangesHash() {
        Article a = article("正文", "摘要");
        String before = ContentHash.of(a);
        a.setLengthType("long");
        assertNotEquals(before, ContentHash.of(a));
    }

    // ---------------------------------------------------------------- touch

    @Test
    @DisplayName("内容变化 → revision 递增且哈希更新")
    void touchBumpsRevisionOnContentChange() {
        Article a = article("旧正文", "摘要");
        a.setContentRevision(3);
        a.setContentHash(ContentHash.of(a));

        a.setContent("新正文");
        boolean bumped = ContentHash.touch(a);

        assertTrue(bumped);
        assertEquals(4, a.getContentRevision());
        assertEquals(ContentHash.of(a), a.getContentHash());
    }

    @Test
    @DisplayName("内容没变 → revision 不动（避免误报冲突）")
    void touchDoesNotBumpWhenUnchanged() {
        Article a = article("正文", "摘要");
        a.setContentRevision(5);
        a.setContentHash(ContentHash.of(a));

        boolean bumped = ContentHash.touch(a);

        assertFalse(bumped);
        assertEquals(5, a.getContentRevision(), "只改分类/标题不该让待发布候选的版本对不上");
    }

    @Test
    @DisplayName("只改浏览量 → revision 不动")
    void touchIgnoresMetrics() {
        Article a = article("正文", "摘要");
        a.setContentRevision(2);
        a.setContentHash(ContentHash.of(a));

        a.setViewsCount(100);
        assertFalse(ContentHash.touch(a));
        assertEquals(2, a.getContentRevision());
    }

    @Test
    @DisplayName("revision 为 null 时按 0 起算，不会 NPE")
    void nullRevisionIsSafe() {
        Article a = article("正文", "摘要");
        a.setContentRevision(null);
        a.setContentHash(null);

        assertTrue(ContentHash.touch(a));
        assertEquals(1, a.getContentRevision());
    }

    @Test
    @DisplayName("哈希是 64 位十六进制（SHA-256）")
    void hashFormat() {
        String h = ContentHash.of(article("x", "y"));
        assertNotNull(h);
        assertEquals(64, h.length());
        assertTrue(h.matches("[0-9a-f]{64}"));
    }
}
