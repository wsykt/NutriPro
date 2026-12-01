package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.entity.NutritionReport;
import com.health.entity.User;
import com.health.repository.NutritionReportRepository;
import com.health.repository.UserRepository;
import com.health.util.NutritionCalculator;
import com.health.util.nutrition.NutritionSnapshot;
import com.health.vo.NutritionReportVO;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.math.BigDecimal;
import java.time.LocalDate;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.stream.Collectors;

import lombok.extern.slf4j.Slf4j;

@Slf4j
@Service
public class NutritionReportService {

    private final NutritionReportRepository reportRepository;
    private final UserRepository userRepository;
    private final DietService dietService;
    private final ObjectMapper objectMapper = new ObjectMapper();

    public NutritionReportService(NutritionReportRepository reportRepository, UserRepository userRepository,
                                  DietService dietService) {
        this.reportRepository = reportRepository;
        this.userRepository = userRepository;
        this.dietService = dietService;
    }

    @Transactional
    public NutritionReport saveReport(Integer userId, Map<String, Object> analysisData) {
        log.info("开始保存营养报告, userId={}, reportDate={}", userId, analysisData.get("reportDate"));
        User user = userRepository.findById(userId).orElseThrow(() -> new RuntimeException("用户不存在"));
        LocalDate reportDate = LocalDate.parse(String.valueOf(analysisData.get("reportDate")));

        Optional<NutritionReport> existing = reportRepository.findByUserIdAndReportDate(userId, reportDate);
        NutritionReport report = existing.orElse(new NutritionReport());

        report.setUserId(userId);
        report.setReportDate(reportDate);
        report.setCrowdType(user.getCrowdType());
        // 同时写入身体指标快照，便于前端查询报告时一并展示
        report.setUserHeight(user.getHeight());
        report.setUserWeight(user.getWeight());
        report.setUserAge(user.getAge());
        report.setUserCrowdType(user.getCrowdType());
        try {
            double bmr = NutritionCalculator.calculateBMR(user.getWeight(), user.getHeight(), user.getAge(), user.getGender());
            report.setUserBmr(bmr);
            if (report.getBmr() == null) report.setBmr(bmr);
        } catch (Exception e) {
            log.warn("BMR 计算失败，跳过: {}", e.getMessage());
        }

        // 报告数值一律由服务端按当前记录重算，不采用客户端/AI 传来的总量，
        // 否则"页面上看到的数"可能和记录实际代表的数不是同一份计算。
        Map<String, Object> analysis = dietService.analyzeDiet(userId, reportDate.toString());
        NutritionSnapshot snapshot = dietService.snapshotDay(userId, reportDate.toString());

        @SuppressWarnings("unchecked")
        Map<String, Object> total = (Map<String, Object>) analysis.get("total");
        if (total != null) {
            report.setTotalCalorie(toDouble(total.get("calorie")));
            report.setTotalProtein(toDouble(total.get("protein")));
            report.setTotalFat(toDouble(total.get("fat")));
            report.setTotalCarb(toDouble(total.get("carb")));
            report.setTotalDietFiber(toDouble(total.get("dietFiber")));
            report.setTotalCalcium(toDouble(total.get("calcium")));
            report.setTotalDha(toDouble(total.get("dha")));
            report.setTotalFolicAcid(toDouble(total.get("folicAcid")));
            warnIfClientTotalDiffers(analysisData, total);
        }

        @SuppressWarnings("unchecked")
        Map<String, Object> userMap = (Map<String, Object>) analysis.get("user");
        if (userMap != null) {
            report.setBmr(toDouble(userMap.get("bmr")));
            report.setIntakeBmrRatio(toDouble(userMap.get("intakeBmrRatio")));
        }

        @SuppressWarnings("unchecked")
        Map<String, Object> status = (Map<String, Object>) analysis.get("status");
        if (status != null) {
            report.setProteinStatus((String) status.get("protein"));
            report.setFatStatus((String) status.get("fat"));
            report.setCarbStatus((String) status.get("carb"));
            report.setCalciumStatus((String) status.get("calcium"));
            report.setFolicAcidStatus((String) status.get("folicAcid"));
            report.setDietFiberStatus((String) status.get("dietFiber"));
            report.setDhaStatus((String) status.get("dha"));
        }

        @SuppressWarnings("unchecked")
        Map<String, Object> calculation = (Map<String, Object>) analysis.get("calculation");
        if (calculation != null) {
            report.setCalcVersion((String) calculation.get("calc_version"));
            report.setFoodDataDigest((String) calculation.get("food_data_digest"));
        }

        @SuppressWarnings("unchecked")
        Map<String, Object> coverage = (Map<String, Object>) analysis.get("coverage");
        if (coverage != null) {
            report.setCoverageJson(coverageSnapshot(coverage));
        }

        // 逐项输入与记录摘要一起留档：旧报告不随当前 food 表或记录改动而漂移。
        report.setRecordDigest(snapshot.getRecordDigest());
        report.setSnapshotJson(toJson(snapshot.toMap()));
        report.setSnapshotState("current");
        report.setCurrentRecordDigest(snapshot.getRecordDigest());

        return reportRepository.save(report);
    }

    private void warnIfClientTotalDiffers(Map<String, Object> analysisData, Map<String, Object> serverTotal) {
        Object raw = analysisData.get("total");
        if (!(raw instanceof Map)) return;
        Map<?, ?> clientTotal = (Map<?, ?>) raw;
        Double clientCalorie = toDouble(clientTotal.get("calorie"));
        Double serverCalorie = toDouble(serverTotal.get("calorie"));
        if (clientCalorie != null && serverCalorie != null
                && Math.abs(clientCalorie - serverCalorie) > 0.05d) {
            log.warn("客户端提交的营养总量与服务器重算不一致，已以服务器为准: client={}, server={}",
                    clientCalorie, serverCalorie);
        }
    }

    private String toJson(Map<String, Object> value) {
        try {
            return objectMapper.writeValueAsString(value);
        } catch (Exception e) {
            throw new IllegalStateException("营养快照序列化失败", e);
        }
    }

    /** 覆盖率快照：让历史报告能说明当时有多少项缺失/近似，避免与新口径混谈。 */
    private String coverageSnapshot(Map<String, Object> coverage) {
        StringBuilder sb = new StringBuilder();
        sb.append("items_total=").append(coverage.get("items_total"))
                .append(";items_counted=").append(coverage.get("items_counted"))
                .append(";items_unresolved=").append(coverage.get("items_unresolved"))
                .append(";items_approximate=").append(coverage.get("items_approximate"))
                .append(";items_state_unknown=").append(coverage.get("items_state_unknown"))
                .append(";complete=").append(coverage.get("complete"));
        return sb.toString();
    }

    /**
     * 读取某日报告时顺带核对快照是否仍对应当前记录。
     *
     * <p>只读：不覆盖旧报告。返回的 {@code snapshot_state} 为
     * {@code current}（记录未变）、{@code stale}（记录已改/删/加，旧数值仍是旧快照）、
     * {@code unverifiable}（旧版本报告没有记录摘要，无法核对）。</p>
     */
    public Optional<NutritionReport> getReportByDate(Integer userId, LocalDate date) {
        Optional<NutritionReport> found = reportRepository.findByUserIdAndReportDate(userId, date);
        if (found.isPresent()) {
            markSnapshotState(userId, date, found.get());
        }
        return found;
    }

    private void markSnapshotState(Integer userId, LocalDate date, NutritionReport report) {
        try {
            String current = dietService.snapshotDay(userId, date.toString()).getRecordDigest();
            report.setCurrentRecordDigest(current);
            if (report.getRecordDigest() == null) {
                report.setSnapshotState("unverifiable");
            } else if (report.getRecordDigest().equals(current)) {
                report.setSnapshotState("current");
            } else {
                report.setSnapshotState("stale");
            }
        } catch (Exception e) {
            // 报告本身仍可读；无法核对时明确标 unverifiable，不假装是最新。
            log.warn("报告快照核对失败: userId={}, date={}, error={}", userId, date, e.getMessage());
            report.setSnapshotState("unverifiable");
        }
    }

    public List<NutritionReport> getUserReports(Integer userId) {
        return reportRepository.findByUserIdOrderByReportDateDesc(userId);
    }

    public List<NutritionReportVO> getUserReportsVO(Integer userId) {
        List<NutritionReport> reports = reportRepository.findByUserIdOrderByReportDateDesc(userId);
        return reports.stream().map(NutritionReportVO::fromEntity).collect(Collectors.toList());
    }

    public List<NutritionReport> getUserReportsBetween(Integer userId, LocalDate startDate, LocalDate endDate) {
        return reportRepository.findByUserIdAndReportDateBetweenOrderByReportDateDesc(userId, startDate, endDate);
    }

    @Transactional
    public void deleteReport(Integer reportId, Integer userId) {
        NutritionReport report = reportRepository.findById(reportId)
                .orElseThrow(() -> new RuntimeException("报告不存在"));
        if (!report.getUserId().equals(userId)) {
            throw new RuntimeException("无权删除此报告");
        }
        reportRepository.delete(report);
    }

    private Double toDouble(Object value) {
        if (value == null) return null;
        if (value instanceof BigDecimal) {
            return ((BigDecimal) value).doubleValue();
        }
        if (value instanceof Number) {
            return ((Number) value).doubleValue();
        }
        try {
            return Double.parseDouble(value.toString());
        } catch (NumberFormatException e) {
            return null;
        }
    }


}