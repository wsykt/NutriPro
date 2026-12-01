package com.health.controller;

import com.health.config.GlobalExceptionHandler;
import com.health.dto.AddMealRequest;
import com.health.entity.DietMeal;
import com.health.entity.User;
import com.health.security.DelegationDeniedException;
import com.health.service.DelegationService;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.http.MediaType;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.Map;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

/**
 * 代管入口的 HTTP 契约：只认 relationId、不认 targetUserId、拒绝同构。
 */
class DelegationControllerTest {

    private DelegationService service;
    private MockMvc mockMvc;
    private UsernamePasswordAuthenticationToken auth;

    @BeforeEach
    void setUp() {
        service = mock(DelegationService.class);
        mockMvc = MockMvcBuilders.standaloneSetup(new DelegationController(service))
                .setControllerAdvice(new GlobalExceptionHandler())
                .build();
        User user = new User();
        user.setUserId(1);
        user.setUsername("guardian-a");
        auth = new UsernamePasswordAuthenticationToken(user, null, Collections.emptyList());
    }

    @Test
    @DisplayName("未登录：401，且不进入代管判定")
    void unauthenticated() throws Exception {
        mockMvc.perform(get("/api/delegation/10/context"))
                .andExpect(status().isUnauthorized())
                .andExpect(jsonPath("$.code").value(401));
    }

    @Test
    @DisplayName("不存在/不属于自己：404 DELEGATION_NOT_FOUND，与越权同构")
    void notFoundIsGeneric() throws Exception {
        when(service.context(eq(1), eq(404), any())).thenThrow(DelegationDeniedException.notFound());

        mockMvc.perform(get("/api/delegation/404/context").principal(auth))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.code").value(404))
                .andExpect(jsonPath("$.errorCode").value("DELEGATION_NOT_FOUND"))
                .andExpect(jsonPath("$.message").value(DelegationDeniedException.NOT_FOUND_MESSAGE));
    }

    @Test
    @DisplayName("代管上下文：subject 由服务端返回，忽略 targetUserId 查询参数")
    void contextIgnoresTargetUserId() throws Exception {
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("relationId", 10);
        data.put("subjectId", 2);
        when(service.context(eq(1), eq(10), any())).thenReturn(data);

        mockMvc.perform(get("/api/delegation/10/context")
                        .param("targetUserId", "999")
                        .param("subjectId", "888")
                        .principal(auth))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.subjectId").value(2));

        verify(service).context(eq(1), eq(10), any());
    }

    @Test
    @DisplayName("代管写入：URL 无 subject，请求体自报 subject 也不会进入服务调用")
    void writeMealIgnoresBodySubject() throws Exception {
        DietMeal meal = new DietMeal();
        meal.setMealId(99);
        meal.setUserId(2);
        meal.setEatDate("2026-11-22");
        meal.setMealType("lunch");
        when(service.writeMeal(eq(1), eq(10), any(AddMealRequest.class), any())).thenReturn(meal);

        String body = "{\"eatDate\":\"2026-11-22\",\"mealType\":\"lunch\",\"subjectId\":888,"
                + "\"userId\":777,\"items\":[]}";
        mockMvc.perform(post("/api/delegation/10/diet/meals")
                        .param("targetUserId", "999")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(body)
                        .principal(auth))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.data.subjectId").value(2))
                .andExpect(jsonPath("$.data.mealId").value(99));

        verify(service).writeMeal(eq(1), eq(10), any(AddMealRequest.class), any());
    }

    @Test
    @DisplayName("动作越界：403 ACTION_NOT_IN_SCOPE")
    void actionOutOfScope() throws Exception {
        when(service.writeMeal(eq(1), eq(10), any(AddMealRequest.class), any()))
                .thenThrow(DelegationDeniedException.from(
                        com.health.security.AccessDenialReason.ACTION_NOT_IN_SCOPE));

        mockMvc.perform(post("/api/delegation/10/diet/meals")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"eatDate\":\"2026-11-22\",\"mealType\":\"lunch\",\"items\":[]}")
                        .principal(auth))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("ACTION_NOT_IN_SCOPE"));
    }

    @Test
    @DisplayName("日期格式非法：400 DELEGATION_INVALID，不把原始串带进查询")
    void invalidDateIsRejected() throws Exception {
        mockMvc.perform(get("/api/delegation/10/diet/2026-13-99").principal(auth))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("DELEGATION_INVALID"));
    }
}
