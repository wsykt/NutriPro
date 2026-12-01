package com.health.service;

import com.health.config.RestClientConfig;
import com.health.util.CircuitBreaker;
import org.junit.jupiter.api.Test;
import org.springframework.http.MediaType;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.test.web.client.MockRestServiceServer;
import org.springframework.web.client.RestTemplate;
import java.util.*;
import static org.mockito.Mockito.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.*;
import static org.springframework.test.web.client.response.MockRestResponseCreators.*;

class AiChatClientFoodIdsTest {
    @Test void selectedIdsAndEvidenceMetadataCrossJavaPythonBoundary() {
        RestClientConfig config = mock(RestClientConfig.class);
        when(config.getAiBaseUrl()).thenReturn("http://localhost:8002/api/v1");
        AiChatClientService client = new AiChatClientService(new CircuitBreaker(), config);
        RestTemplate template = new RestTemplate();
        ReflectionTestUtils.setField(client, "restTemplateLong", template);
        MockRestServiceServer server = MockRestServiceServer.bindTo(template).build();
        server.expect(requestTo("http://localhost:8002/api/v1/articles/mother-draft"))
                .andExpect(content().json("{\"topic\":\"蛋白质\",\"target_crowd\":\"健身\",\"food_ids\":[1,4]}"))
                .andRespond(withSuccess("{\"code\":200,\"data\":{\"response\":\"母稿\",\"pipeline_version\":\"food-evidence-v1\",\"food_dataset\":{\"dataset_id\":\"food-dataset:hash\"}}}", MediaType.APPLICATION_JSON));
        Map<String, Object> result = client.generateArticleMotherDraftPayload("蛋白质", "健身", null, Arrays.asList(1,4));
        assertEquals("food-evidence-v1", result.get("pipeline_version"));
        assertEquals("food-dataset:hash", ((Map) result.get("food_dataset")).get("dataset_id"));
        server.verify();
    }
}
