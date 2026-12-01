package com.health.controller;

import com.health.config.GlobalExceptionHandler;
import com.health.entity.User;
import com.health.service.DietMealWriteService;
import com.health.service.DietService;
import com.health.service.FamilyRelationService;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.http.MediaType;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.Authentication;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.request.MockHttpServletRequestBuilder;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import static org.hamcrest.Matchers.containsString;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.delete;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.put;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

/**
 * 饮食接口的<b>路由层</b>授权测试（docs/203 / docs/226 / docs/308 方案 A）。
 *
 * <p>与 {@code SubjectAccessPolicyTest}（纯策略函数）分开：这里走真实的
 * MVC 参数绑定 + 全局异常处理，专门验证三件只在路由层才会暴露的事：</p>
 * <ol>
 *   <li>请求里的 {@code userId}/{@code targetUserId} 参数和请求体字段都<b>不能</b>改写
 *       实际操作人——身份只认认证信息；</li>
 *   <li>收口后旧入口带他人的 {@code targetUserId} 一律 403 {@code DELEGATION_REQUIRED}，
 *       且在查关系、碰业务之前就拒绝（业务层与关系层都必须零调用）；</li>
 *   <li>本人路径（未指定或显式传自己）不受影响。</li>
 * </ol>
 */
@DisplayName("饮食路由层授权（真实 MVC 绑定）")
class DietRouteAuthorizationTest {

    private static final String ADD_BODY =
            "{\"eatDate\":\"2026-11-14\",\"mealType\":\"午餐\","
                    + "\"items\":[{\"foodId\":3,\"eatWeight\":200}]}";

    private DietService dietService;
    private DietMealWriteService mealWriteService;
    private FamilyRelationService relationService;
    private MockMvc mvc;

    @BeforeEach
    void setUp() {
        dietService = mock(DietService.class);
        mealWriteService = mock(DietMealWriteService.class);
        relationService = mock(FamilyRelationService.class);
        mvc = MockMvcBuilders.standaloneSetup(
                        new DietController(dietService, mealWriteService, relationService))
                .setControllerAdvice(new GlobalExceptionHandler())
                .build();
    }

    @Test
    @DisplayName("伪造 userId 参数与请求体字段：写入仍落在认证用户身上")
    void forgedIdentityParamsCannotChangeActor() throws Exception {
        mvc.perform(post("/api/diet/add")
                        .principal(auth(7))
                        .param("userId", "99")
                        .param("targetUserId", "")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("{\"userId\":99,\"actorId\":99,\"eatDate\":\"2026-11-14\","
                                + "\"mealType\":\"午餐\",\"items\":[{\"foodId\":3,\"eatWeight\":200}]}"))
                .andExpect(status().isOk());

        verify(dietService).addMeal(eq(7), any());
        verify(dietService, never()).addMeal(eq(99), any());
    }

    @Test
    @DisplayName("未登录：401，且不会触发任何业务写入")
    void unauthenticatedIs401() throws Exception {
        mvc.perform(post("/api/diet/add")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(ADD_BODY))
                .andExpect(status().isUnauthorized());

        verifyNoInteractions(dietService, mealWriteService, relationService);
    }

    /**
     * 核心回归：即使旧关系判定本会放行（已确认监护人），旧入口也不能再以他人身份操作。
     *
     * <p>只断言 403 不够：必须同时证明没有查关系、没有碰业务——
     * 拦在入口但已经写库等于没拦。</p>
     */
    @Test
    @DisplayName("已确认监护人也必须走新入口：403 DELEGATION_REQUIRED，业务层与关系层零调用")
    void confirmedGuardianCannotUseLegacyTargetUserId() throws Exception {
        // 前提：旧的布尔判定本会放行。收口后这个桩不应被查询。
        when(relationService.isConfirmedGuardian(7, 9)).thenReturn(true);

        mvc.perform(post("/api/diet/add")
                        .principal(auth(7))
                        .param("targetUserId", "9")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(ADD_BODY))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.code").value(403))
                .andExpect(jsonPath("$.errorCode").value("DELEGATION_REQUIRED"))
                .andExpect(jsonPath("$.message").value(containsString("/api/delegation")));

        verifyNoInteractions(dietService, mealWriteService, relationService);
    }

    @Test
    @DisplayName("六个旧入口全部在入口处拒绝：403 DELEGATION_REQUIRED，零业务/零关系查询")
    void allLegacyEndpointsRejectForeignTarget() throws Exception {
        MockHttpServletRequestBuilder[] requests = {
                post("/api/diet/add").contentType(MediaType.APPLICATION_JSON).content(ADD_BODY),
                put("/api/diet/meal/100").contentType(MediaType.APPLICATION_JSON).content(ADD_BODY),
                delete("/api/diet/meal/100").param("expectedRevision", "3"),
                get("/api/diet/meal/100/analysis"),
                get("/api/diet/date/2026-11-14"),
                get("/api/diet/analyze/2026-11-14")
        };

        for (MockHttpServletRequestBuilder request : requests) {
            mvc.perform(request.principal(auth(7)).param("targetUserId", "9"))
                    .andExpect(status().isForbidden())
                    .andExpect(jsonPath("$.errorCode").value("DELEGATION_REQUIRED"))
                    .andExpect(jsonPath("$.message").value(containsString("/api/delegation")));
        }

        verifyNoInteractions(dietService, mealWriteService, relationService);
    }

    @Test
    @DisplayName("显式传本人 targetUserId：仍按本人处理，不误伤")
    void explicitSelfTargetIsAllowed() throws Exception {
        mvc.perform(post("/api/diet/add")
                        .principal(auth(7))
                        .param("targetUserId", "7")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(ADD_BODY))
                .andExpect(status().isOk());

        verify(dietService).addMeal(eq(7), any());
        verifyNoInteractions(relationService);
    }

    @Test
    @DisplayName("不传 targetUserId：仍按本人处理，不误伤")
    void absentTargetIsAllowed() throws Exception {
        mvc.perform(post("/api/diet/add")
                        .principal(auth(7))
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(ADD_BODY))
                .andExpect(status().isOk());

        verify(dietService).addMeal(eq(7), any());
        verifyNoInteractions(relationService);
    }

    private static Authentication auth(int userId) {
        User user = new User();
        user.setUserId(userId);
        user.setUsername("user-" + userId);
        return new UsernamePasswordAuthenticationToken(user, null);
    }
}
