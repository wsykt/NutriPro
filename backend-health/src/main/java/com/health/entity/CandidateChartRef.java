package com.health.entity;

import lombok.Data;
import javax.persistence.*;

/**
 * 候选文章对某张图的**固定引用**（docs/174）。
 *
 * <p>存的是 {@code chartId + evidenceDigest}，不是"当前最新版本"。
 * 这样上游出了新证据，旧候选仍然指着它当初引用的那一版，不会被静默换图。</p>
 */
@Data
@Entity
@Table(name = "article_candidate_chart_ref",
        uniqueConstraints = @UniqueConstraint(columnNames = {"candidateId", "chartId"}))
public class CandidateChartRef {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(nullable = false)
    private Integer candidateId;

    @Column(nullable = false, length = 64)
    private String chartId;

    /** 固定引用：一旦写入，更新图表必须显式重新 attach。 */
    @Column(nullable = false, length = 64)
    private String evidenceDigest;

    @Column(nullable = false, length = 32)
    private String evidenceVersion;

    @Column(nullable = false, length = 32)
    private String createdAt;
}
