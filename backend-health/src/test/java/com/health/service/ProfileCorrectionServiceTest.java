package com.health.service;

import com.health.entity.BodyMetricsHistory;
import com.health.entity.ProfileCorrectionLog;
import com.health.entity.User;
import com.health.repository.BodyMetricsHistoryRepository;
import com.health.repository.ProfileCorrectionLogRepository;
import com.health.repository.UserRepository;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;

import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

@DisplayName("档案更正落库服务测试（docs/228）")
class ProfileCorrectionServiceTest {

    private UserRepository userRepository;
    private BodyMetricsHistoryRepository historyRepository;
    private ProfileCorrectionLogRepository correctionLogRepository;
    private ProfileCorrectionService service;

    private User user;

    @BeforeEach
    void setUp() {
        userRepository = mock(UserRepository.class);
        historyRepository = mock(BodyMetricsHistoryRepository.class);
        correctionLogRepository = mock(ProfileCorrectionLogRepository.class);
        service = new ProfileCorrectionService(userRepository, historyRepository, correctionLogRepository);

        user = new User("u1", "p");
        user.setUserId(7);
        user.setWeight(70.0);
        user.setHeight(170.0);
        user.setAge(30);
        user.setGender("男");
        user.setCrowdType("普通人");
        when(userRepository.findById(7)).thenReturn(Optional.of(user));
    }

    private static Map<String, Object> correction(String field, Object value) {
        Map<String, Object> one = new LinkedHashMap<>();
        one.put("field", field);
        one.put("value", value);
        return one;
    }

    @Test
    @DisplayName("明确陈述的体重更正：改档案 + 留旧值 + 同步当天快照")
    void appliesWeightCorrectionWithAudit() {
        when(correctionLogRepository.existsByUserIdAndTurnRefAndFieldAndNewValue(
                anyInt(), anyString(), anyString(), anyString())).thenReturn(false);
        when(historyRepository.findByUserIdAndRecordDate(eq(7), anyString()))
                .thenReturn(Optional.empty());

        Map<String, Object> result = service.apply(7, 7,
                Collections.singletonList(correction("weight_kg", 62)),
                "我体重改成62kg了", "conv-1", "conv-1#trace-1", "trace-1");

        assertEquals(62.0, user.getWeight());
        ArgumentCaptor<ProfileCorrectionLog> captor =
                ArgumentCaptor.forClass(ProfileCorrectionLog.class);
        verify(correctionLogRepository).save(captor.capture());
        ProfileCorrectionLog row = captor.getValue();
        assertEquals("weight_kg", row.getField());
        assertEquals("70", row.getOldValue());
        assertEquals("62", row.getNewValue());
        assertEquals("我体重改成62kg了", row.getSourceText());
        assertEquals("conv-1", row.getConversationId());
        assertEquals("conv-1#trace-1", row.getTurnRef());
        assertEquals("chat", row.getSourceChannel());
        assertEquals(7, row.getActorId());

        verify(userRepository).save(user);
        ArgumentCaptor<BodyMetricsHistory> historyCaptor =
                ArgumentCaptor.forClass(BodyMetricsHistory.class);
        verify(historyRepository).save(historyCaptor.capture());
        assertEquals(62.0, historyCaptor.getValue().getWeight());

        assertEquals(1, ((List<?>) result.get("changed")).size());
    }

    @Test
    @DisplayName("过敏原等高风险字段绝不写库")
    void rejectsHighRiskField() {
        Map<String, Object> result = service.apply(7, 7,
                Arrays.asList(correction("allergic_foods", "花生")),
                "我对花生过敏", "conv-1", "conv-1#trace-1", "trace-1");

        assertEquals(1, ((List<?>) result.get("rejected")).size());
        assertEquals(0, ((List<?>) result.get("changed")).size());
        verify(userRepository, never()).save(any(User.class));
        verify(correctionLogRepository, never()).save(any(ProfileCorrectionLog.class));
    }

    @Test
    @DisplayName("值未变化：不写档案、不留痕")
    void unchangedValueWritesNothing() {
        Map<String, Object> result = service.apply(7, 7,
                Collections.singletonList(correction("weight_kg", 70)),
                "我体重70kg", "conv-1", "conv-1#trace-1", "trace-1");

        assertEquals(1, ((List<?>) result.get("unchanged")).size());
        verify(userRepository, never()).save(any(User.class));
        verify(correctionLogRepository, never()).save(any(ProfileCorrectionLog.class));
    }

    @Test
    @DisplayName("超范围值被拒绝，不写库")
    void rejectsOutOfRangeValue() {
        Map<String, Object> result = service.apply(7, 7,
                Arrays.asList(correction("weight_kg", 999), correction("age", 30.5)),
                "我体重999kg，30.5岁", "conv-1", "conv-1#trace-1", "trace-1");

        assertEquals(2, ((List<?>) result.get("rejected")).size());
        verify(userRepository, never()).save(any(User.class));
        verify(correctionLogRepository, never()).save(any(ProfileCorrectionLog.class));
    }

    @Test
    @DisplayName("同一轮次同字段同值重放：去重，不重复留痕")
    void sameTurnReplayIsDeduplicated() {
        when(correctionLogRepository.existsByUserIdAndTurnRefAndFieldAndNewValue(
                7, "conv-1#trace-1", "weight_kg", "62")).thenReturn(true);

        Map<String, Object> result = service.apply(7, 7,
                Collections.singletonList(correction("weight_kg", 62)),
                "我体重改成62kg了", "conv-1", "conv-1#trace-1", "trace-1");

        assertEquals(1, ((List<?>) result.get("deduplicated")).size());
        verify(userRepository, never()).save(any(User.class));
        verify(correctionLogRepository, never()).save(any(ProfileCorrectionLog.class));
    }

    @Test
    @DisplayName("用户不存在：抛错由控制器转 404，不产生任何写入")
    void missingUserFailsClosed() {
        when(userRepository.findById(9)).thenReturn(Optional.empty());

        assertThrows(IllegalArgumentException.class, () ->
                service.apply(9, 9, Collections.singletonList(correction("weight_kg", 62)),
                        "我体重改成62kg了", "conv-1", "conv-1#trace-1", "trace-1"));
        verify(correctionLogRepository, never()).save(any(ProfileCorrectionLog.class));
    }
}
