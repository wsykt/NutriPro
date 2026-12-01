package com.health.service;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.dto.FoodDTO;
import com.health.entity.Article;
import com.health.entity.ArticleCandidate;
import com.health.entity.Food;
import com.health.repository.ArticleCandidateRepository;
import com.health.repository.ArticlePublicationRepository;
import com.health.repository.ArticleRepository;
import com.health.repository.FoodRepository;
import com.health.util.BusinessException;
import com.health.util.ErrorCode;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.springframework.web.server.ResponseStatusException;

import java.math.BigDecimal;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

/**
 * 食物口径用途门禁（docs/340 §4.2、docs/341）。
 *
 * <p>两段都要测：① 目录 DTO 必须把状态透传出去（键在 null 时也不能消失）；
 * ② Java 入口在**调模型之前**只放行 confirmed，四种失败各用独立错误码。</p>
 */
@DisplayName("食物口径用途门禁")
class FoodBasisStatusGateTest {

    final ArticleRepository articles = mock(ArticleRepository.class);
    final ArticleCandidateRepository candidateRows = mock(ArticleCandidateRepository.class);
    final ArticlePublicationRepository pubs = mock(ArticlePublicationRepository.class);
    final FoodRepository foods = mock(FoodRepository.class);
    final AiChatClientService ai = mock(AiChatClientService.class);
    final ArticleGenerationArtifactService artifacts = mock(ArticleGenerationArtifactService.class);
    final ObjectMapper mapper = new ObjectMapper().findAndRegisterModules();
    final ArticleCandidateService staging = new ArticleCandidateService(articles, candidateRows, pubs,
            mock(com.health.repository.ArticleReviewLedgerRepository.class), new FoodSourceGuard(foods), mapper, new TestFaultSwitch());
    final ArticleCandidateGenerationService service = new ArticleCandidateGenerationService(articles, foods, ai,
            staging, artifacts, mapper);
    final FoodService foodService = new FoodService(foods, mock(FoodBasisReviewService.class));

    // ---------------- ① 目录透传 ----------------

    /**
     * 这是本轮最容易漏的一条：`application.yml` 是 non_null，
     * 不加 @JsonInclude(ALWAYS) 时 null 会让键消失，AI 侧就会把
     * "状态缺失"误报成"契约缺口"。
     */
    @Test
    @DisplayName("目录 JSON：状态为 null 时键仍然存在")
    void basisStatusKeySurvivesNonNullInclusion() throws Exception {
        ObjectMapper nonNull = new ObjectMapper().setSerializationInclusion(JsonInclude.Include.NON_NULL);
        FoodDTO dto = new FoodDTO();
        dto.setFoodId(358);
        dto.setFoodName("菠菜");
        String json = nonNull.writeValueAsString(dto);
        assertTrue(json.contains("\"basisReviewStatus\":null"), json);
        assertFalse(json.contains("calorie"), "空营养字段仍应被 non_null 省掉：" + json);
    }

    @Test
    @DisplayName("目录 JSON：库值原样透传，不兜底成 pending/confirmed")
    void basisStatusValueIsPassedThroughUnchanged() throws Exception {
        ObjectMapper nonNull = new ObjectMapper().setSerializationInclusion(JsonInclude.Include.NON_NULL);
        FoodDTO dto = new FoodDTO();
        dto.setFoodId(1);
        dto.setBasisReviewStatus("retracted");
        assertTrue(nonNull.writeValueAsString(dto).contains("\"basisReviewStatus\":\"retracted\""));
    }

    @Test
    @DisplayName("toDTO 带状态：单条目录与列表两条路径都带")
    void catalogAndListBothCarryBasisStatus() {
        Food food = approvedFood(358, "pending");
        when(foods.findById(358)).thenReturn(Optional.of(food));
        when(foods.findAllApproved()).thenReturn(Collections.singletonList(food));

        Map<String, Object> detail = foodService.catalogDetail(358);
        assertEquals("pending", ((FoodDTO) detail.get("food")).getBasisReviewStatus());

        List<FoodDTO> listed = foodService.getAllApprovedFoods();
        assertEquals(1, listed.size());
        assertEquals("pending", listed.get(0).getBasisReviewStatus());

        Food empty = approvedFood(21, null);
        when(foods.findById(21)).thenReturn(Optional.of(empty));
        assertNull(foodService.getFoodById(21).getBasisReviewStatus(), "null 必须保持 null，不能变成 pending");
    }

    // ---------------- ② 入口门禁 ----------------

    @Test
    @DisplayName("confirmed 夹具：放行并落库（验收夹具，不是审批）")
    void confirmedFixtureStillProducesCandidate() {
        baseline();
        when(foods.findById(358)).thenReturn(Optional.of(approvedFood(358, "confirmed")));
        when(candidateRows.save(any())).thenAnswer(call -> call.getArgument(0));
        when(ai.generateArticleMotherDraftPayload(anyString(), anyString(), isNull(), anyList(), anyString(), eq(74)))
                .thenReturn(payload(358));

        ArticleCandidate row = service.generate(74, Arrays.asList(358));

        assertNotNull(row);
        verify(ai, times(1)).generateArticleMotherDraftPayload(anyString(), anyString(), isNull(),
                anyList(), anyString(), eq(74));
        verify(candidateRows, times(1)).save(any());
    }

    @Test
    @DisplayName("pending：FOOD_BASIS_PENDING，不调模型、不落库")
    void pendingIsRejectedBeforeModelCall() {
        baseline();
        when(foods.findById(358)).thenReturn(Optional.of(approvedFood(358, "pending")));

        BusinessException error = assertThrows(BusinessException.class, () -> service.generate(74, Arrays.asList(358)));

        assertEquals(ErrorCode.FOOD_BASIS_PENDING, error.getErrorCode());
        assertEquals(400, error.getRawStatusCode());
        assertTrue(error.getReason().contains("358"), error.getReason());
        verifyNoInteractions(ai, candidateRows, artifacts);
    }

    @Test
    @DisplayName("空状态：FOOD_BASIS_MISSING（与 pending 区分）")
    void blankOrNullStatusReportsMissing() {
        for (String value : Arrays.asList(null, "", "   ")) {
            baseline();
            when(foods.findById(21)).thenReturn(Optional.of(approvedFood(21, value)));

            BusinessException error = assertThrows(BusinessException.class,
                    () -> service.generate(74, Arrays.asList(21)));

            assertEquals(ErrorCode.FOOD_BASIS_MISSING, error.getErrorCode(), "取值=" + value);
            assertNotEquals(ErrorCode.FOOD_BASIS_PENDING, error.getErrorCode());
        }
        verifyNoInteractions(ai, candidateRows);
    }

    @Test
    @DisplayName("撤回类：FOOD_BASIS_RETRACTED（四种写法同码）")
    void withdrawnStatusesAreRejected() {
        for (String value : Arrays.asList("retracted", "rejected", "revoked", "withdrawn", "RETRACTED")) {
            baseline();
            when(foods.findById(1)).thenReturn(Optional.of(approvedFood(1, value)));

            BusinessException error = assertThrows(BusinessException.class,
                    () -> service.generate(74, Arrays.asList(1)));

            assertEquals(ErrorCode.FOOD_BASIS_RETRACTED, error.getErrorCode(), "取值=" + value);
        }
        verifyNoInteractions(ai, candidateRows);
    }

    @Test
    @DisplayName("未知取值：FOOD_BASIS_UNKNOWN，fail-closed")
    void unknownStatusFailsClosed() {
        baseline();
        when(foods.findById(1)).thenReturn(Optional.of(approvedFood(1, "approved")));

        BusinessException error = assertThrows(BusinessException.class, () -> service.generate(74, Arrays.asList(1)));

        assertEquals(ErrorCode.FOOD_BASIS_UNKNOWN, error.getErrorCode());
        verifyNoInteractions(ai, candidateRows);
    }

    /**
     * 单行图（只选一种食物）：AI 侧的图表核对对少于 2 行的图整块跳过，
     * 所以这条只能由入口挡住。用例刻意只用 1 个 foodId。
     */
    @Test
    @DisplayName("单行图：入口拦住（不依赖 AI 侧行数检查）")
    void singleFoodChartIsBlockedAtEntry() {
        baseline();
        when(foods.findById(358)).thenReturn(Optional.of(approvedFood(358, "pending")));

        BusinessException error = assertThrows(BusinessException.class, () -> service.generate(74, Arrays.asList(358)));

        assertEquals(ErrorCode.FOOD_BASIS_PENDING, error.getErrorCode());
        verify(ai, never()).generateArticleMotherDraftPayload(anyString(), anyString(), isNull(), anyList(),
                anyString(), any());
        verifyNoInteractions(candidateRows);
    }

    @Test
    @DisplayName("多食物逐个判：任一未批即整体拒绝")
    void oneBadRecordRejectsTheWholeChart() {
        baseline();
        when(foods.findById(358)).thenReturn(Optional.of(approvedFood(358, "confirmed")));
        when(foods.findById(287)).thenReturn(Optional.of(approvedFood(287, "pending")));

        BusinessException error = assertThrows(BusinessException.class,
                () -> service.generate(74, Arrays.asList(358, 287)));

        assertEquals(ErrorCode.FOOD_BASIS_PENDING, error.getErrorCode());
        verifyNoInteractions(ai, candidateRows);
    }

    @Test
    @DisplayName("公开发布状态仍先判：未公开的食物不泄露口径状态")
    void unpublishedFoodKeepsShowingNotFoundStyleMessage() {
        baseline();
        Food unpublished = new Food();
        unpublished.setFoodId(9);
        unpublished.setStatus("pending");
        unpublished.setBasisReviewStatus("pending");
        when(foods.findById(9)).thenReturn(Optional.of(unpublished));

        ResponseStatusException error = assertThrows(ResponseStatusException.class,
                () -> service.generate(74, Arrays.asList(9)));

        assertEquals(400, error.getRawStatusCode());
        assertEquals("选中的食物不存在或尚未公开", error.getReason());
        verifyNoInteractions(ai, candidateRows);
    }

    @Test
    @DisplayName("状态判定大小写不敏感：CONFIRMED 与 confirmed 同义")
    void confirmedIsCaseInsensitive() {
        baseline();
        when(foods.findById(358)).thenReturn(Optional.of(approvedFood(358, " Confirmed ")));
        when(candidateRows.save(any())).thenAnswer(call -> call.getArgument(0));
        when(ai.generateArticleMotherDraftPayload(anyString(), anyString(), isNull(), anyList(), anyString(), eq(74)))
                .thenReturn(payload(358));

        assertNotNull(service.generate(74, Arrays.asList(358)));
    }

    // ---------------- 夹具 ----------------

    private Food approvedFood(Integer id, String basisStatus) {
        Food food = new Food();
        food.setFoodId(id);
        food.setFoodName("夹具食物" + id);
        food.setFoodCategory("蔬菜");
        food.setStatus("approved");
        food.setBasisReviewStatus(basisStatus);
        food.setProtein(BigDecimal.valueOf(2.6));
        return food;
    }

    private Article baseline() {
        Article article = new Article();
        article.setId(74);
        article.setTitle("蛋白质");
        article.setTopic("健身蛋白质");
        article.setAudience("健身");
        article.setContent("生成前正文");
        article.setLengthType("medium");
        when(articles.findById(74)).thenReturn(Optional.of(article));
        return article;
    }

    private Map<String, Object> payload(Integer foodId) {
        Map<String, Object> data = new HashMap<>();
        data.put("response", "【#COMMON_BEGIN#】\n候选正文\n【#COMMON_END#】\n"
                + "【#DEEP_PLUS_BEGIN#】\n深入\n【#DEEP_PLUS_END#】\n【#REF_LIST#】\n[1] 来源");
        Map<String, Object> dataset = new HashMap<>();
        dataset.put("dataset_id", "food-dataset:hash");
        dataset.put("basis", "每100克可食部");
        dataset.put("rows", Collections.singletonList(Collections.singletonMap("food_id", foodId)));
        data.put("food_dataset", dataset);
        data.put("pipeline_version", "food-evidence-v1");
        return data;
    }
}
