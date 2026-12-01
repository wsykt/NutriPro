package com.health.util;

import com.health.entity.Article;

import java.util.LinkedHashMap;
import java.util.Map;

/**
 * 文章内容快照（T5，2026-10-27）。
 *
 * 发布前存一份、回滚时还原，两边必须用**同一套字段口径** —— 否则"存进去的"和
 * "读出来的"对不上，回滚会把文章恢复成残缺状态。
 *
 * 只处理内容字段。**不回退**浏览量、点赞、收藏这些用户互动数据：
 * 回滚是"把文章内容退回上一版"，不是"把时间倒流"。
 */
public final class ArticleSnapshot {

    private ArticleSnapshot() {
    }

    /** 生成快照。只含可 JSON 序列化的基本类型，不直接序列化 JPA 实体。 */
    public static Map<String, Object> toMap(Article a) {
        Map<String, Object> m = new LinkedHashMap<>();
        if (a == null) return m;
        m.put("id", a.getId());
        m.put("title", a.getTitle());
        m.put("lengthType", a.getLengthType());
        m.put("content", a.getContent());
        m.put("summary", a.getSummary());
        m.put("contentShort", a.getContentShort());
        m.put("contentMedium", a.getContentMedium());
        m.put("contentLong", a.getContentLong());
        m.put("summaryShort", a.getSummaryShort());
        m.put("summaryMedium", a.getSummaryMedium());
        m.put("summaryLong", a.getSummaryLong());
        m.put("sourcesJson", a.getSourcesJson());
        // 逐段证据随内容一起快照/还原：回滚到旧正文却留着新证据，读者会看到对不上的来源。
        m.put("evidenceJson", a.getEvidenceJson());
        m.put("wordCount", a.getWordCount());
        m.put("status", a.getStatus());
        m.put("contentRevision", a.getContentRevision());
        m.put("contentHash", a.getContentHash());
        return m;
    }

    /**
     * 用快照还原文章内容。
     *
     * **不还原** id（那是身份不是内容）、**不还原** contentRevision / contentHash
     * （还原本身是一次新的内容写入，版本必须往前走，由 ContentHash.touch 计算）。
     * **不碰**浏览量、点赞。
     *
     * @return 是否实际恢复了内容字段（快照为空时返回 false）
     */
    public static boolean apply(Article a, Map<String, Object> snapshot) {
        if (a == null || snapshot == null || snapshot.isEmpty()) return false;
        a.setTitle(str(snapshot.get("title")));
        a.setLengthType(str(snapshot.get("lengthType")));
        a.setContent(str(snapshot.get("content")));
        a.setSummary(str(snapshot.get("summary")));
        a.setContentShort(str(snapshot.get("contentShort")));
        a.setContentMedium(str(snapshot.get("contentMedium")));
        a.setContentLong(str(snapshot.get("contentLong")));
        a.setSummaryShort(str(snapshot.get("summaryShort")));
        a.setSummaryMedium(str(snapshot.get("summaryMedium")));
        a.setSummaryLong(str(snapshot.get("summaryLong")));
        a.setSourcesJson(str(snapshot.get("sourcesJson")));
        a.setEvidenceJson(str(snapshot.get("evidenceJson")));
        Object wc = snapshot.get("wordCount");
        if (wc instanceof Number) a.setWordCount(((Number) wc).intValue());
        return true;
    }

    private static String str(Object o) {
        return o == null ? null : String.valueOf(o);
    }

    /**
     * 会进公开面的正文四字段（docs/351）。
     *
     * <p>图表可以出现在任意一版正文里，滚到哪一版由 {@code lengthType} 决定 ——
     * 所以食物引用回查必须逐字段做，不能只看 {@code content}。</p>
     */
    public static Map<String, String> contentFields(Article a) {
        Map<String, String> m = new LinkedHashMap<>();
        if (a == null) return m;
        m.put("content", a.getContent());
        m.put("contentShort", a.getContentShort());
        m.put("contentMedium", a.getContentMedium());
        m.put("contentLong", a.getContentLong());
        return m;
    }
}
