package com.health.controller;

import com.health.entity.FamilyRelation;
import com.health.repository.BodyMetricsHistoryRepository;
import com.health.repository.DietItemRepository;
import com.health.repository.DietMealRepository;
import com.health.repository.ExerciseRecordRepository;
import com.health.repository.FamilyRelationRepository;
import com.health.repository.FoodRepository;
import com.health.repository.RecipeIngredientRepository;
import com.health.repository.RecipeRepository;
import com.health.repository.UserRepository;
import com.health.service.DietService;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.util.Optional;

import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

/**
 * 内部关系查询端点的契约测试（AI 分派前置鉴权的数据源）。
 *
 * <p>本组用例要钉住三件容易"看起来接好了、实际能被绕过"的事：</p>
 * ① 调用方身份：没有/错误 {@code X-Internal-Token} 一律 401；
 * ② 单对查询：缺 actorId 或 subjectId 直接 400，不能退化成"按 subject 列出关系"；
 * ③ 状态映射：confirmed / pending / rejected / none / self 五种结论各自可区分，
 *    本人查询不触发关系表读取。
 */
@DisplayName("内部关系查询端点：身份、参数与状态映射")
class InternalRelationEndpointTest {

    private FamilyRelationRepository relationRepository;
    private InternalToolsController controller;
    private MockMvc mvc;

    @BeforeEach
    void setUp() {
        relationRepository = mock(FamilyRelationRepository.class);
        controller = new InternalToolsController(
                mock(DietMealRepository.class), mock(DietItemRepository.class),
                mock(FoodRepository.class), mock(ExerciseRecordRepository.class),
                mock(BodyMetricsHistoryRepository.class), mock(RecipeRepository.class),
                mock(RecipeIngredientRepository.class), mock(UserRepository.class),
                relationRepository, mock(DietService.class));
        setToken("secret-tok");
        mvc = MockMvcBuilders.standaloneSetup(controller).build();
    }

    private void setToken(String value) {
        try {
            java.lang.reflect.Field f =
                    InternalToolsController.class.getDeclaredField("internalToken");
            f.setAccessible(true);
            f.set(controller, value);
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    private static FamilyRelation relation(String status) {
        FamilyRelation r = new FamilyRelation();
        r.setGuardianId(101);
        r.setWardId(202);
        r.setStatus(status);
        return r;
    }

    // ---------------- 调用方身份 ----------------

    @Test
    @DisplayName("未带 X-Internal-Token：401，且不读关系表")
    void missingTokenIsRejected() throws Exception {
        mvc.perform(get("/api/internal/tools/relation")
                        .param("actorId", "101").param("subjectId", "202"))
                .andExpect(status().isUnauthorized())
                .andExpect(jsonPath("$.ok").value(false));
        verify(relationRepository, never()).findByGuardianIdAndWardId(anyInt(), anyInt());
    }

    @Test
    @DisplayName("错误 X-Internal-Token：401，且不读关系表")
    void wrongTokenIsRejected() throws Exception {
        mvc.perform(get("/api/internal/tools/relation")
                        .header("X-Internal-Token", "wrong")
                        .param("actorId", "101").param("subjectId", "202"))
                .andExpect(status().isUnauthorized())
                .andExpect(jsonPath("$.ok").value(false));
        verify(relationRepository, never()).findByGuardianIdAndWardId(anyInt(), anyInt());
    }

    @Test
    @DisplayName("服务端未配置令牌（空）：一律拒绝，不允许裸奔")
    void blankConfiguredTokenRejectsEverything() throws Exception {
        setToken("");
        mvc.perform(get("/api/internal/tools/relation")
                        .header("X-Internal-Token", "")
                        .param("actorId", "101").param("subjectId", "202"))
                .andExpect(status().isUnauthorized());
        mvc.perform(get("/api/internal/tools/relation")
                        .header("X-Internal-Token", "anything")
                        .param("actorId", "101").param("subjectId", "202"))
                .andExpect(status().isUnauthorized());
        verify(relationRepository, never()).findByGuardianIdAndWardId(anyInt(), anyInt());
    }

    // ---------------- 单对参数 ----------------

    @Test
    @DisplayName("缺 subjectId：400，不退化成按 actor 列出关系")
    void missingSubjectIsRejected() throws Exception {
        mvc.perform(get("/api/internal/tools/relation")
                        .header("X-Internal-Token", "secret-tok")
                        .param("actorId", "101"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.ok").value(false))
                .andExpect(jsonPath("$.code").value("RELATION_QUERY_INVALID_ARGUMENT"));
        verify(relationRepository, never()).findByGuardianIdAndWardId(anyInt(), anyInt());
    }

    @Test
    @DisplayName("缺 actorId 或 id 非正数：400")
    void invalidArgumentsAreRejected() throws Exception {
        mvc.perform(get("/api/internal/tools/relation")
                        .header("X-Internal-Token", "secret-tok")
                        .param("subjectId", "202"))
                .andExpect(status().isBadRequest());
        mvc.perform(get("/api/internal/tools/relation")
                        .header("X-Internal-Token", "secret-tok")
                        .param("actorId", "0").param("subjectId", "202"))
                .andExpect(status().isBadRequest());
        mvc.perform(get("/api/internal/tools/relation")
                        .header("X-Internal-Token", "secret-tok")
                        .param("actorId", "101").param("subjectId", "-1"))
                .andExpect(status().isBadRequest());
    }

    // ---------------- 状态映射 ----------------

    @Test
    @DisplayName("confirmed：guardian=true")
    void confirmedRelation() throws Exception {
        when(relationRepository.findByGuardianIdAndWardId(101, 202))
                .thenReturn(Optional.of(relation("confirmed")));
        mvc.perform(get("/api/internal/tools/relation")
                        .header("X-Internal-Token", "secret-tok")
                        .param("actorId", "101").param("subjectId", "202"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.ok").value(true))
                .andExpect(jsonPath("$.data.relation").value("confirmed"))
                .andExpect(jsonPath("$.data.exists").value(true))
                .andExpect(jsonPath("$.data.guardian").value(true));
    }

    @Test
    @DisplayName("pending / rejected：状态可区分，guardian=false")
    void pendingAndRejectedRelations() throws Exception {
        when(relationRepository.findByGuardianIdAndWardId(101, 202))
                .thenReturn(Optional.of(relation("pending")));
        mvc.perform(get("/api/internal/tools/relation")
                        .header("X-Internal-Token", "secret-tok")
                        .param("actorId", "101").param("subjectId", "202"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.relation").value("pending"))
                .andExpect(jsonPath("$.data.guardian").value(false));

        when(relationRepository.findByGuardianIdAndWardId(101, 202))
                .thenReturn(Optional.of(relation("rejected")));
        mvc.perform(get("/api/internal/tools/relation")
                        .header("X-Internal-Token", "secret-tok")
                        .param("actorId", "101").param("subjectId", "202"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.relation").value("rejected"))
                .andExpect(jsonPath("$.data.guardian").value(false));
    }

    @Test
    @DisplayName("无关系：relation=none，exists=false")
    void noRelation() throws Exception {
        when(relationRepository.findByGuardianIdAndWardId(101, 202))
                .thenReturn(Optional.empty());
        mvc.perform(get("/api/internal/tools/relation")
                        .header("X-Internal-Token", "secret-tok")
                        .param("actorId", "101").param("subjectId", "202"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.relation").value("none"))
                .andExpect(jsonPath("$.data.exists").value(false))
                .andExpect(jsonPath("$.data.guardian").value(false));
    }

    @Test
    @DisplayName("未知状态值：按 none 处理（fail-closed，不把脏数据当授权）")
    void unknownStatusFallsBackToNone() throws Exception {
        when(relationRepository.findByGuardianIdAndWardId(101, 202))
                .thenReturn(Optional.of(relation("weird")));
        mvc.perform(get("/api/internal/tools/relation")
                        .header("X-Internal-Token", "secret-tok")
                        .param("actorId", "101").param("subjectId", "202"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.relation").value("none"))
                .andExpect(jsonPath("$.data.guardian").value(false));
    }

    @Test
    @DisplayName("本人查询：relation=self，且不读关系表")
    void selfQueryDoesNotHitRepository() throws Exception {
        mvc.perform(get("/api/internal/tools/relation")
                        .header("X-Internal-Token", "secret-tok")
                        .param("actorId", "101").param("subjectId", "101"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.relation").value("self"))
                .andExpect(jsonPath("$.data.guardian").value(false));
        verify(relationRepository, never()).findByGuardianIdAndWardId(anyInt(), anyInt());
    }
}
