package com.health.entity;

import lombok.Data;
import javax.persistence.*;

/**
 * 图表证据包（docs/174）。
 *
 * <p>一张图对应一条或多条证据记录：同一 {@code chartId} 可以有多个版本，
 * 由 {@code evidenceDigest} 区分。<b>新版本出现不代表旧引用失效</b> ——
 * 候选文章固定引用某个 digest，只要那条记录还在、资源摘要一致，就继续有效。</p>
 */
@Data
@Entity
@Table(name = "chart_evidence",
        uniqueConstraints = @UniqueConstraint(columnNames = {"chartId", "evidenceDigest"}))
public class ChartEvidence {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(nullable = false, length = 64)
    private String chartId;

    /** 证据包自身的规范化摘要，候选文章引用的就是这个值。 */
    @Column(nullable = false, length = 64)
    private String evidenceDigest;

    @Column(nullable = false, length = 32)
    private String evidenceVersion;

    /** 完整证据包 JSON（含记录、图注、未核状态、措辞边界）。 */
    @Column(columnDefinition = "TEXT")
    private String payloadJson;

    /**
     * 存储载荷的摘要。读取时重算一次，用来发现"库里的 JSON 被改过"。
     *
     * <p>与 {@code evidenceDigest} 不同：后者是业务身份（候选引用的就是它），
     * 前者是**存储完整性**校验，两者不混用。</p>
     */
    @Column(length = 64)
    private String payloadSha256;

    /** 图表资源摘要，用于校验"图还是不是那张图"。 */
    @Column(nullable = false, length = 64)
    private String chartAssetSha256;

    /**
     * 图表二进制。**不用 {@code @Lob}** —— SQLite 方言下 Lob 的读取路径会抛
     * 数据访问异常（实测：注册成功但再查 500）。直接映射 BLOB 列即可。
     */
    @Column(nullable = false, columnDefinition = "BLOB")
    private byte[] chartAsset;

    /** active / revoked。撤回是显式动作，不是"被新版本顶掉"。 */
    @Column(nullable = false, length = 16)
    private String status;

    @Column(nullable = false, length = 32)
    private String createdAt;
}
