package com.health.controller;

import com.health.service.AiChatClientService;
import org.junit.jupiter.api.*;
import org.junit.jupiter.api.extension.ExtendWith;
import org.springframework.context.annotation.*;
import org.springframework.security.access.AccessDeniedException;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.config.annotation.method.configuration.EnableGlobalMethodSecurity;
import org.springframework.security.core.authority.AuthorityUtils;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.context.ContextConfiguration;
import org.springframework.test.context.junit.jupiter.SpringExtension;
import org.springframework.beans.factory.annotation.Autowired;
import java.util.*;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

@ExtendWith(SpringExtension.class)
@ContextConfiguration(classes=KnowledgeReviewControllerTest.Config.class)
class KnowledgeReviewControllerTest {
    @Configuration @EnableGlobalMethodSecurity(prePostEnabled=true)
    static class Config {
        @Bean AiChatClientService ai() { return mock(AiChatClientService.class); }
        @Bean(name={"aiRestTemplate","aiRestTemplateLong"})
        org.springframework.web.client.RestTemplate template() { return mock(org.springframework.web.client.RestTemplate.class); }
        @Bean KnowledgeReviewController controller(AiChatClientService ai) { return new KnowledgeReviewController(ai); }
    }
    @Autowired KnowledgeReviewController controller;
    @Autowired AiChatClientService ai;
    @BeforeEach void prepare() { reset(ai); asRole("ADMIN"); }
    @AfterEach void cleanup() { SecurityContextHolder.clearContext(); }
    void asRole(String role) {
        SecurityContextHolder.getContext().setAuthentication(new UsernamePasswordAuthenticationToken(
                "tester", "unused", AuthorityUtils.createAuthorityList("ROLE_"+role)));
    }
    @Test void regularUserCannotReadCandidates() {
        asRole("USER");
        assertThrows(AccessDeniedException.class, () -> controller.browse(0,12,"","","",""));
        assertThrows(AccessDeniedException.class, () -> controller.detail("who-diet-salt-v1"));
        verifyNoInteractions(ai);
    }
    @Test void adminQueryPreservesChineseAndSpecialCharacters() {
        Map<String,Object> response=new LinkedHashMap<>();
        response.put("code",200);response.put("data",Collections.singletonMap("items",Collections.emptyList()));
        when(ai.getForEncodedMap(anyString(),anyString())).thenReturn(response);
        assertEquals(200,controller.browse(0,12,"钠 &","pending_review","","").getStatusCodeValue());
        verify(ai).getForEncodedMap("/knowledge/review-batches?page=0&size=12&q=%E9%92%A0+%26&status=pending_review&kind=&document_class=","待审知识读取");
    }
    @Test void invalidPaginationNeverCallsAi() {
        assertEquals(400,controller.browse(-1,12,"","","","").getStatusCodeValue());
        assertEquals(400,controller.browse(0,51,"","","","").getStatusCodeValue());
        verifyNoInteractions(ai);
    }
    @Test void sourceClassIsValidatedAndForwarded() {
        Map<String,Object> response=new LinkedHashMap<>();
        response.put("code",200);response.put("data",Collections.singletonMap("items",Collections.emptyList()));
        when(ai.getForEncodedMap(anyString(),anyString())).thenReturn(response);
        assertEquals(200,controller.browse(0,12,"","","","group_standard").getStatusCodeValue());
        verify(ai).getForEncodedMap("/knowledge/review-batches?page=0&size=12&q=&status=&kind=&document_class=group_standard","待审知识读取");
        reset(ai);
        assertEquals(400,controller.browse(0,12,"","","","invalid").getStatusCodeValue());
        verifyNoInteractions(ai);
    }
    @Test void downstreamFailureRemainsVisibleWithoutLeakingInternalError() {
        when(ai.getForEncodedMap(anyString(),anyString())).thenReturn(Collections.singletonMap("error","internal secret"));
        assertEquals(502,controller.browse(0,12,"","","","").getStatusCodeValue());
        assertFalse(controller.browse(0,12,"","","","").getBody().toString().contains("internal secret"));
    }
}
