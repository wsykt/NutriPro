package com.health.repository;

import com.health.entity.ChartEvidence;
import org.springframework.data.jpa.repository.JpaRepository;
import java.util.List;
import java.util.Optional;

public interface ChartEvidenceRepository extends JpaRepository<ChartEvidence, Long> {
    Optional<ChartEvidence> findByChartIdAndEvidenceDigest(String chartId, String evidenceDigest);
    List<ChartEvidence> findByChartIdOrderByIdDesc(String chartId);
}
