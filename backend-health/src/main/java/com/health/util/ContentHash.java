package com.health.util;

import com.health.entity.Article;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;

/**
 * 文章内容版本与哈希（T3，2026-10-27）。
 *
 * 为什么需要
 * ----------
 * 没有内容版本，就无法回答"审核针对的是哪一版内容"。审核通过之后管理员改一个数字，
 * {@code reviewStatus} 还是 {@code approved} —— 审核实际已经失效，但系统毫不知情。
 *
 * 有了 {@code contentRevision} + {@code contentHash}：
 * - 候选记录自己生成时基于哪一版（{@code baseArticleRevision}）
 * - 审核记录自己针对的是哪一份内容（{@code reviewedPayloadHash}）
 * - 发布时用 expectedRevision 做 CAS，原稿变了就拒绝
 *
 * 口径（必须固定，否则哈希会漂）
 * ------------------------------
 * 1. **UTF-8** 编码
 * 2. **字段按固定顺序**（不是字典序 —— 显式列出比排序更可控，改字段时一眼能看出）
 * 3. **换行统一为 \n**（Windows 下编辑过的内容不能和 Linux 算成两份）
 * 4. **缺失与空字符串必须区分**：null 写成 {@code \0NULL}，空串写成 {@code \0EMPTY}
 * 5. 带 {@code schema_version}，将来改投影口径时旧哈希不会和新哈希混淆
 *
 * **不参与哈希的字段**：viewsCount、likesCount、收藏、评论等互动指标。
 * 方案明确要求「浏览次数等非内容变化不应使候选无故过期」—— 读者一访问就变 stale
 * 是不可接受的。
 */
public final class ContentHash {

    /** 投影口径版本。改投影字段时+1，避免新旧哈希混为一谈。 */
    public static final String SCHEMA_VERSION = "v1";

    /** null 的占位：必须与空字符串区分开（"字段缺失"和"写了但为空"是两件事） */
    private static final String NULL_MARK = "\u0000NULL";
    private static final String EMPTY_MARK = "\u0000EMPTY";

    private ContentHash() {
    }

    /**
     * 计算文章的内容哈希。
     *
     * 投影字段：正文、摘要、三个篇幅的正文与摘要、引用、篇幅类型。
     * 这些是"读者能看到、审核要看"的东西。分类、质量分这类元数据不进来 ——
     * 它们由审核流程单独管理，混进内容哈希会让"只改了分类"也被判成内容变化。
     */
    public static String of(Article a) {
        if (a == null) return null;
        StringBuilder sb = new StringBuilder(256);
        sb.append("schema=").append(SCHEMA_VERSION).append('\n');
        field(sb, "lengthType", a.getLengthType());
        field(sb, "content", a.getContent());
        field(sb, "summary", a.getSummary());
        field(sb, "contentShort", a.getContentShort());
        field(sb, "contentMedium", a.getContentMedium());
        field(sb, "contentLong", a.getContentLong());
        field(sb, "summaryShort", a.getSummaryShort());
        field(sb, "summaryMedium", a.getSummaryMedium());
        field(sb, "summaryLong", a.getSummaryLong());
        field(sb, "sourcesJson", a.getSourcesJson());
        return sha256(sb.toString());
    }

    /**
     * 内容变更后刷新版本与哈希。
     *
     * **所有写正文/摘要/引用的入口都必须调用它**，否则 CAS 保护会被旧入口绕过 ——
     * 一个不递增 revision 的写入口，等于给并发冲突开了后门。
     *
     * **只有内容哈希真的变了才递增版本**：只改标题、分类、标签这类元数据时不动版本，
     * 否则"改个分类"也会让待发布候选的 expectedRevision 对不上，变成误报冲突。
     *
     * 调用时机：必须在所有 setXxx 之后、save 之前。
     *
     * @return 版本是否发生了递增
     */
    public static boolean touch(Article a) {
        if (a == null) return false;
        String newHash = of(a);
        if (newHash.equals(a.getContentHash())) {
            return false;
        }
        int rev = a.getContentRevision() == null ? 0 : a.getContentRevision();
        a.setContentRevision(rev + 1);
        a.setContentHash(newHash);
        return true;
    }

    /** 判断两份内容是否一致（null 安全） */
    public static boolean sameContent(String hashA, String hashB) {
        return hashA != null && hashA.equals(hashB);
    }

    private static void field(StringBuilder sb, String name, String value) {
        sb.append(name).append('=');
        if (value == null) {
            sb.append(NULL_MARK);
        } else if (value.isEmpty()) {
            sb.append(EMPTY_MARK);
        } else {
            sb.append(normalize(value));
        }
        sb.append('\n');
    }

    /** 换行统一：\r\n 和 \r 都归一成 \n，避免同内容在不同编辑器下算出不同哈希 */
    private static String normalize(String s) {
        return s.replace("\r\n", "\n").replace('\r', '\n');
    }

    public static String sha256(String input) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] digest = md.digest(input.getBytes(StandardCharsets.UTF_8));
            StringBuilder hex = new StringBuilder(64);
            for (byte b : digest) {
                hex.append(String.format("%02x", b));
            }
            return hex.toString();
        } catch (Exception e) {
            throw new IllegalStateException("SHA-256 不可用", e);
        }
    }
}
