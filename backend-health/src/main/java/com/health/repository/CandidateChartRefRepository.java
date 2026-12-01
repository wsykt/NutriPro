package com.health.repository;

import com.health.entity.CandidateChartRef;
import org.springframework.data.jpa.repository.JpaRepository;
import java.util.List;
import java.util.Optional;

public interface CandidateChartRefRepository extends JpaRepository<CandidateChartRef, Long> {
    Optional<CandidateChartRef> findByCandidateIdAndChartId(Integer candidateId, String chartId);
    List<CandidateChartRef> findByCandidateIdOrderByIdAsc(Integer candidateId);
}
