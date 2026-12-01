package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.entity.User;
import com.health.repository.AiConversationRecordRepository;
import com.health.repository.UserRepository;
import com.health.security.AccessDenialReason;
import com.health.security.SubjectAccessDeniedException;
import com.health.security.SubjectAccessService;
import com.health.util.CircuitBreaker;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.HashMap;
import java.util.Optional;
import java.util.concurrent.atomic.AtomicBoolean;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyBoolean;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * 在途任务授权撤销测试（docs/203）。
 *
 * <p>场景：监护人（1）代被监护人（7）发起 AI 咨询，AI 调用耗时较长；在被监护人
 * 撤销代管之后，任务才拿到结果。<b>结果不能写进被监护人账下</b>——否则"撤销即时
 * 生效"只对下一次请求成立，对已经在跑的任务不成立。</p>
 */
class AiConsultInFlightRevocationTest {

    private UserRepository userRepository;
    private AiConversationRecordRepository recordRepository;
    private AiChatContextBuilder contextBuilder;
    private AiChatClientService aiChatClient;
    private FamilyRelationService relationService;
    private AiConsultService service;

    @BeforeEach
    void setUp() {
        userRepository = mock(UserRepository.class);
        recordRepository = mock(AiConversationRecordRepository.class);
        contextBuilder = mock(AiChatContextBuilder.class);
        aiChatClient = mock(AiChatClientService.class);
        relationService = mock(FamilyRelationService.class);

        service = new AiConsultService(mock(CircuitBreaker.class), userRepository, recordRepository,
                contextBuilder, aiChatClient);
        ReflectionTestUtils.setField(service, "subjectAccessService",
                new SubjectAccessService(relationService));
    }

    private void stubCommonCalls(AtomicBoolean revoked) {
        User ward = new User();
        ward.setUserId(7);
        ward.setUsername("ward");
        when(userRepository.findById(7)).thenReturn(Optional.of(ward));
        when(contextBuilder.buildHealthSnapshot(any(User.class), anyString())).thenReturn(new HashMap<>());
        when(aiChatClient.getObjectMapper()).thenReturn(new ObjectMapper());
        when(relationService.isConfirmedGuardian(1, 7)).thenAnswer(inv -> !revoked.get());
        when(relationService.isRevokedRelation(1, 7)).thenAnswer(inv -> revoked.get());
    }

    @Test
    @DisplayName("关系在任务途中被撤销：拒绝写入，不落库")
    void revokedDuringTaskDoesNotPersist() {
        AtomicBoolean revoked = new AtomicBoolean(false);
        stubCommonCalls(revoked);
        when(aiChatClient.callAiService(eq(7), anyString(), any(), anyBoolean(), any(), any()))
                .thenAnswer(inv -> {
                    // AI 调用期间，被监护人解除了代管
                    revoked.set(true);
                    return "建议少油少盐";
                });

        SubjectAccessDeniedException ex = assertThrows(SubjectAccessDeniedException.class,
                () -> service.consult(1, 7, "今天吃什么", false, null, null));

        assertEquals(AccessDenialReason.RELATION_REVOKED, ex.getReason());
        verify(recordRepository, never()).save(any());
    }

    @Test
    @DisplayName("关系仍然有效：正常落库（对照组，证明上面的拒绝不是因桩失效）")
    void validRelationStillPersists() {
        AtomicBoolean revoked = new AtomicBoolean(false);
        stubCommonCalls(revoked);
        when(aiChatClient.callAiService(eq(7), anyString(), any(), anyBoolean(), any(), any()))
                .thenReturn("建议少油少盐");
        when(recordRepository.save(any())).thenAnswer(inv -> inv.getArgument(0));

        service.consult(1, 7, "今天吃什么", false, null, null);

        verify(recordRepository, times(1)).save(any());
    }
}
