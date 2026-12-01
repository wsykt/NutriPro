package com.health.service;
import com.health.config.RestClientConfig;
import com.health.util.CircuitBreaker;
import org.junit.jupiter.api.Test;
import org.springframework.http.MediaType;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.test.web.client.MockRestServiceServer;
import org.springframework.web.client.RestTemplate;
import static org.mockito.Mockito.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.*;
import static org.springframework.test.web.client.response.MockRestResponseCreators.*;

class AiChatClientEncodedGetTest {
    @Test void chineseQueryIsNotDoubleEncodedAcrossRestTemplate() {
        RestClientConfig config=mock(RestClientConfig.class);
        when(config.getAiBaseUrl()).thenReturn("http://localhost:8002/api/v1");
        AiChatClientService client=new AiChatClientService(new CircuitBreaker(),config);
        RestTemplate template=new RestTemplate();
        ReflectionTestUtils.setField(client,"restTemplate",template);
        MockRestServiceServer server=MockRestServiceServer.bindTo(template).build();
        server.expect(requestTo("http://localhost:8002/api/v1/knowledge/review-batches?q=%E9%92%A0+%26"))
            .andRespond(withSuccess("{\"code\":200,\"data\":{}}",MediaType.APPLICATION_JSON));
        assertEquals(200,client.getForEncodedMap("/knowledge/review-batches?q=%E9%92%A0+%26","knowledge").get("code"));
        server.verify();
    }
}
