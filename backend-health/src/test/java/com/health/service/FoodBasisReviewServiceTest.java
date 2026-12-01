package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.dto.FoodBasisReviewRequest;
import com.health.entity.Food;
import com.health.entity.FoodBasisAudit;
import com.health.repository.FoodBasisAuditRepository;
import com.health.repository.FoodRepository;
import com.health.util.BusinessException;
import com.health.util.ErrorCode;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.dao.DataIntegrityViolationException;

import java.math.BigDecimal;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.*;

/**
 * 食物口径审核状态迁移（docs/354 A、docs/355）。
 *
 * <p>钉住四件事：① 只有 pending/retracted 能确认、只有 confirmed 能撤回；
 * ② 证据（来源版本/定位/数值范围/口径）与记录逐项核对，缺项 400、对不上 409；
 * ③ 重复请求不改状态、不重复记审计；④ 状态与审计同事务，审计写失败整笔回滚。</p>
 */
@DisplayName("食物口径审核：状态迁移与同事务审计")
class FoodBasisReviewServiceTest {

    final FoodRepository foods = mock(FoodRepository.class);
    final FoodBasisAuditRepository audits = mock(FoodBasisAuditRepository.class);
    final ObjectMapper mapper = new ObjectMapper().findAndRegisterModules();
    final FoodBasisReviewService service = new FoodBasisReviewService(foods, audits, mapper);

    Food food;
    Food confirmedView;

    @BeforeEach
    void setUp() {
        food = food(358, "pending", "2.6");
        confirmedView = food(358, "confirmed", "2.6");
        when(foods.findById(358)).thenReturn(Optional.of(food), Optional.of(confirmedView));
    }

    private static Food food(int id, String status, String protein) {
        Food f = new Food();
        f.setFoodId(id);
        f.setFoodName("菠菜");
        f.setFoodCategory("蔬菜");
        f.setStatus("approved");
        f.setProtein(new BigDecimal(protein));
        f.setBasisReviewStatus(status);
        return f;
    }

    private static FoodBasisReviewRequest confirmRequest() {
        FoodBasisReviewRequest request = new FoodBasisReviewRequest();
        request.action = "confirm";
        request.reason = "逐值核对成分表后确认";
        FoodBasisReviewRequest.Evidence evidence = new FoodBasisReviewRequest.Evidence();
        evidence.sourceVersion = "中国食物成分表 第6版 2018";
        evidence.locator = "表6-2 第358行";
        Map<String, FoodBasisReviewRequest.NumericRange> ranges = new LinkedHashMap<>();
        FoodBasisReviewRequest.NumericRange range = new FoodBasisReviewRequest.NumericRange();
        range.min = new BigDecimal("2.5");
        range.max = new BigDecimal("2.7");
        ranges.put("protein", range);
        evidence.numericRange = ranges;
        FoodBasisReviewRequest.Basis basis = new FoodBasisReviewRequest.Basis();
        basis.foodState = "raw";
        basis.preparationMethod = "生";
        basis.edibleBasis = true;
        basis.unit = "g";
        basis.denominator = "每100克";
        evidence.basis = basis;
        request.evidence = evidence;
        return request;
    }

    private FoodBasisAudit capturedAudit() {
        ArgumentCaptor<FoodBasisAudit> captor = ArgumentCaptor.forClass(FoodBasisAudit.class);
        verify(audits).saveAndFlush(captor.capture());
        return captor.getValue();
    }

    // ------------------------------------------------------------ 确认

    @Test
    @DisplayName("pending + 完整证据 → CAS 确认并写一条 CONFIRM 审计")
    void confirmFromPendingBindsEvidenceAndAudits() {
        when(foods.casConfirmBasisReview(eq(358), eq("pending"), eq("raw"), eq("生"),
                eq(new BigDecimal("100")), eq(1), eq("中国食物成分表 第6版 2018"))).thenReturn(1);

        Food result = service.confirm(358, confirmRequest(), 7, "admin", null);

        assertEquals("confirmed", result.getBasisReviewStatus());
        FoodBasisAudit audit = capturedAudit();
        assertEquals("CONFIRM", audit.getAction());
        assertEquals("pending", audit.getFromStatus());
        assertEquals("confirmed", audit.getToStatus());
        assertEquals("中国食物成分表 第6版 2018", audit.getEvidenceVersion());
        assertEquals("表6-2 第358行", audit.getEvidenceLocator());
        assertEquals("admin", audit.getOperatorName());
        assertEquals(7, audit.getOperatorId());
        assertNotNull(audit.getEvidenceJson());
        assertTrue(audit.getEvidenceJson().contains("protein"));
        verify(audits, times(1)).saveAndFlush(any(FoodBasisAudit.class));
    }

    @Test
    @DisplayName("已 confirmed 的重复确认 → 不改状态、不再记审计")
    void duplicateConfirmIsNoOp() {
        food.setBasisReviewStatus("confirmed");
        when(foods.findById(358)).thenReturn(Optional.of(food));

        Food result = service.confirm(358, confirmRequest(), 7, "admin", null);

        assertEquals("confirmed", result.getBasisReviewStatus());
        verify(foods, never()).casConfirmBasisReview(anyInt(), anyString(), anyString(), anyString(),
                any(BigDecimal.class), anyInt(), anyString());
        verifyNoInteractions(audits);
    }

    @Test
    @DisplayName("缺证据 → 400 FOOD_BASIS_EVIDENCE_REQUIRED，不写状态与审计")
    void confirmWithoutEvidenceIsRejected() {
        FoodBasisReviewRequest request = confirmRequest();
        request.evidence = null;

        BusinessException e = assertThrows(BusinessException.class,
                () -> service.confirm(358, request, 7, "admin", null));

        assertEquals(ErrorCode.FOOD_BASIS_EVIDENCE_REQUIRED, e.getErrorCode());
        assertEquals(400, e.getStatus().value());
        verifyNoInteractions(audits);
        verify(foods, never()).casConfirmBasisReview(anyInt(), anyString(), anyString(), anyString(),
                any(BigDecimal.class), anyInt(), anyString());
    }

    @Test
    @DisplayName("数值范围不包含记录实际值 → 409 FOOD_BASIS_EVIDENCE_MISMATCH")
    void confirmRejectsOutOfRangeValue() {
        FoodBasisReviewRequest request = confirmRequest();
        request.evidence.numericRange.get("protein").min = new BigDecimal("3.0");
        request.evidence.numericRange.get("protein").max = new BigDecimal("3.2");

        BusinessException e = assertThrows(BusinessException.class,
                () -> service.confirm(358, request, 7, "admin", null));

        assertEquals(ErrorCode.FOOD_BASIS_EVIDENCE_MISMATCH, e.getErrorCode());
        assertTrue(e.getReason().contains("2.6"));
        verifyNoInteractions(audits);
    }

    @Test
    @DisplayName("来源版本与记录已登记的不一致 → 409，不按请求覆盖")
    void confirmRejectsSourceVersionMismatch() {
        food.setSourceVersion("中国食物成分表 第6版 2018");
        FoodBasisReviewRequest request = confirmRequest();
        request.evidence.sourceVersion = "另一个来源 2024";

        BusinessException e = assertThrows(BusinessException.class,
                () -> service.confirm(358, request, 7, "admin", null));

        assertEquals(ErrorCode.FOOD_BASIS_EVIDENCE_MISMATCH, e.getErrorCode());
        verifyNoInteractions(audits);
    }

    @Test
    @DisplayName("口径不是每100克可食部 → 409")
    void confirmRejectsWrongBasis() {
        FoodBasisReviewRequest request = confirmRequest();
        request.evidence.basis.denominator = "每份";

        BusinessException e = assertThrows(BusinessException.class,
                () -> service.confirm(358, request, 7, "admin", null));

        assertEquals(ErrorCode.FOOD_BASIS_EVIDENCE_MISMATCH, e.getErrorCode());
        verifyNoInteractions(audits);
    }

    @Test
    @DisplayName("缺原因 → 400 FOOD_BASIS_REASON_REQUIRED")
    void reasonIsRequired() {
        FoodBasisReviewRequest request = confirmRequest();
        request.reason = "   ";

        BusinessException e = assertThrows(BusinessException.class,
                () -> service.confirm(358, request, 7, "admin", null));

        assertEquals(ErrorCode.FOOD_BASIS_REASON_REQUIRED, e.getErrorCode());
        verifyNoInteractions(audits);
    }

    @Test
    @DisplayName("CAS 返回 0（并发被改）→ 409 FOOD_BASIS_STATE_CONFLICT，不记审计")
    void concurrentChangeLosesTheCas() {
        when(foods.casConfirmBasisReview(anyInt(), anyString(), anyString(), anyString(),
                any(BigDecimal.class), anyInt(), anyString())).thenReturn(0);

        BusinessException e = assertThrows(BusinessException.class,
                () -> service.confirm(358, confirmRequest(), 7, "admin", null));

        assertEquals(ErrorCode.FOOD_BASIS_STATE_CONFLICT, e.getErrorCode());
        assertEquals(409, e.getStatus().value());
        verifyNoInteractions(audits);
    }

    @Test
    @DisplayName("expectedCurrentStatus 与当前不一致 → 409，不碰库")
    void expectedStatusMismatchIsConflict() {
        FoodBasisReviewRequest request = confirmRequest();
        request.expectedCurrentStatus = "retracted";

        BusinessException e = assertThrows(BusinessException.class,
                () -> service.confirm(358, request, 7, "admin", null));

        assertEquals(ErrorCode.FOOD_BASIS_STATE_CONFLICT, e.getErrorCode());
        verifyNoInteractions(audits);
    }

    @Test
    @DisplayName("审计写入失败 → 500 FOOD_BASIS_AUDIT_FAILED（状态由事务回滚）")
    void auditFailureRollsBack() {
        when(foods.casConfirmBasisReview(anyInt(), anyString(), anyString(), anyString(),
                any(BigDecimal.class), anyInt(), anyString())).thenReturn(1);
        when(audits.saveAndFlush(any(FoodBasisAudit.class)))
                .thenThrow(new DataIntegrityViolationException("injected audit failure"));

        BusinessException e = assertThrows(BusinessException.class,
                () -> service.confirm(358, confirmRequest(), 7, "admin", null));

        assertEquals(ErrorCode.FOOD_BASIS_AUDIT_FAILED, e.getErrorCode());
        assertEquals(500, e.getStatus().value());
    }

    // ------------------------------------------------------------ 撤回

    @Test
    @DisplayName("confirmed → retracted：CAS 撤回并写一条 RETRACT 审计")
    void retractFromConfirmedAudits() {
        Food row = food(358, "confirmed", "2.6");
        row.setSourceVersion("中国食物成分表 第6版 2018");
        Food retractedView = food(358, "retracted", "2.6");
        when(foods.findById(358)).thenReturn(Optional.of(row), Optional.of(retractedView));
        when(foods.casRetractBasisReview(358, "confirmed")).thenReturn(1);

        FoodBasisReviewRequest request = new FoodBasisReviewRequest();
        request.action = "retract";
        request.reason = "复核发现取样口径错误";
        Food result = service.retract(358, request, 7, "admin", null);

        assertEquals("retracted", result.getBasisReviewStatus());
        FoodBasisAudit audit = capturedAudit();
        assertEquals("RETRACT", audit.getAction());
        assertEquals("confirmed", audit.getFromStatus());
        assertEquals("retracted", audit.getToStatus());
        assertEquals("中国食物成分表 第6版 2018", audit.getEvidenceVersion());
        assertEquals("admin", audit.getOperatorName());
    }

    @Test
    @DisplayName("pending 记录不能撤回 → 409，不记审计")
    void retractPendingIsConflict() {
        FoodBasisReviewRequest request = new FoodBasisReviewRequest();
        request.action = "retract";
        request.reason = "试图撤回";

        BusinessException e = assertThrows(BusinessException.class,
                () -> service.retract(358, request, 7, "admin", null));

        assertEquals(ErrorCode.FOOD_BASIS_STATE_CONFLICT, e.getErrorCode());
        verifyNoInteractions(audits);
        verify(foods, never()).casRetractBasisReview(anyInt(), anyString());
    }

    @Test
    @DisplayName("已 retracted 的重复撤回 → 不改状态、不再记审计")
    void duplicateRetractIsNoOp() {
        Food row = food(358, "retracted", "2.6");
        when(foods.findById(358)).thenReturn(Optional.of(row));
        FoodBasisReviewRequest request = new FoodBasisReviewRequest();
        request.reason = "重复撤回";

        Food result = service.retract(358, request, 7, "admin", null);

        assertEquals("retracted", result.getBasisReviewStatus());
        verify(foods, never()).casRetractBasisReview(anyInt(), anyString());
        verifyNoInteractions(audits);
    }

    @Test
    @DisplayName("撤回缺原因 → 400 FOOD_BASIS_REASON_REQUIRED")
    void retractRequiresReason() {
        Food row = food(358, "confirmed", "2.6");
        when(foods.findById(358)).thenReturn(Optional.of(row));

        BusinessException e = assertThrows(BusinessException.class,
                () -> service.retract(358, new FoodBasisReviewRequest(), 7, "admin", null));

        assertEquals(ErrorCode.FOOD_BASIS_REASON_REQUIRED, e.getErrorCode());
        verifyNoInteractions(audits);
    }

    // ------------------------------------------------ 来源/数值变更导致确认失效

    @Test
    @DisplayName("confirmed 记录来源或数值变更 → 迁移到 pending 并写 INVALIDATE")
    void confirmedRecordIsInvalidatedOnEdit() {
        Food row = food(358, "confirmed", "2.6");
        when(foods.casInvalidateBasisReview(358)).thenReturn(1);

        boolean result = service.invalidateIfConfirmed(row, Arrays.asList("protein"), 7, "admin");

        assertTrue(result);
        FoodBasisAudit audit = capturedAudit();
        assertEquals("INVALIDATE", audit.getAction());
        assertEquals("confirmed", audit.getFromStatus());
        assertEquals("pending", audit.getToStatus());
        assertTrue(audit.getReason().contains("protein"));
    }

    @Test
    @DisplayName("非 confirmed 记录编辑 → 不迁移、不记审计")
    void pendingRecordIsNotInvalidated() {
        Food row = food(358, "pending", "2.6");

        boolean result = service.invalidateIfConfirmed(row, Collections.singletonList("protein"), 7, "admin");

        assertFalse(result);
        verify(foods, never()).casInvalidateBasisReview(anyInt());
        verifyNoInteractions(audits);
    }
}
