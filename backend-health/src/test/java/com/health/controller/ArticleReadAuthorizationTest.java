package com.health.controller;

import com.health.entity.Article;
import com.health.service.ArticleService;
import com.health.service.AsyncArticleTaskService;
import org.junit.jupiter.api.*;
import org.junit.jupiter.api.extension.ExtendWith;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.context.annotation.*;
import org.springframework.security.access.AccessDeniedException;
import org.springframework.security.authentication.AnonymousAuthenticationToken;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.config.annotation.method.configuration.EnableGlobalMethodSecurity;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.authority.AuthorityUtils;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.test.context.ContextConfiguration;
import org.springframework.test.context.junit.jupiter.SpringExtension;
import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.*;

@ExtendWith(SpringExtension.class)
@ContextConfiguration(classes=ArticleReadAuthorizationTest.Config.class)
class ArticleReadAuthorizationTest {
    @Configuration @EnableGlobalMethodSecurity(prePostEnabled=true)
    static class Config {
        @Bean ArticleController controller() { return new ArticleController(); }
    }
    @Autowired ArticleController controller;
    @MockBean ArticleService articles;
    @MockBean AsyncArticleTaskService tasks;
    @BeforeEach void setup() { reset(articles,tasks); anonymous(); }
    @AfterEach void cleanup() { SecurityContextHolder.clearContext(); }
    private Authentication anonymous() {
        Authentication auth=new AnonymousAuthenticationToken("test-key","anonymousUser",AuthorityUtils.createAuthorityList("ROLE_ANONYMOUS"));
        SecurityContextHolder.getContext().setAuthentication(auth);return auth;
    }
    private Authentication asRole(String role) {
        Authentication auth=new UsernamePasswordAuthenticationToken("reviewer","unused",AuthorityUtils.createAuthorityList("ROLE_"+role));
        SecurityContextHolder.getContext().setAuthentication(auth);return auth;
    }
    @Test void anonymousCanListPublishedButCannotRequestUnpublished() {
        controller.getAllArticles(null,null,null);
        verify(articles).getPublishedArticles();
        assertThrows(AccessDeniedException.class,()->controller.getAllArticles(null,null,true));
        assertThrows(AccessDeniedException.class,()->controller.getAllArticles("运动营养",null,true));
        verify(articles,never()).getAllArticlesForAdmin();
    }
    @Test void ordinaryUserCannotReadUnpublishedOrInternalReports() {
        asRole("USER");
        assertThrows(AccessDeniedException.class,()->controller.getAllArticles(null,null,true));
        assertThrows(AccessDeniedException.class,()->controller.getQualityReport(74));
        assertThrows(AccessDeniedException.class,()->controller.getTaskStatus("task-id"));
        assertThrows(AccessDeniedException.class,()->controller.listKnowledgeDocuments(20));
        assertThrows(AccessDeniedException.class,()->controller.getRagHotStats());
        verifyNoInteractions(articles,tasks);
    }
    @Test void anonymousCannotReadInternalReports() {
        assertThrows(AccessDeniedException.class,()->controller.getQualityReport(74));
        assertThrows(AccessDeniedException.class,()->controller.getTaskStatus("task-id"));
        verifyNoInteractions(articles,tasks);
    }
    @Test void publicDetailUsesPublishedOnlyAndReturnsNotFoundForHiddenRows() {
        assertEquals(404,controller.getArticleById(74,anonymous()).getStatusCodeValue());
        verify(articles).getArticleByIdWithView(74,false);
        Article published=new Article();published.setStatus("published");
        when(articles.getArticleByIdWithView(75,false)).thenReturn(published);
        assertEquals(200,controller.getArticleById(75,asRole("USER")).getStatusCodeValue());
    }
    @Test void adminRetainsPreviewAndInternalReadAccess() {
        Authentication admin=asRole("ADMIN");
        Article draft=new Article();draft.setStatus("pending_review");
        when(articles.getArticleByIdWithView(74,true)).thenReturn(draft);
        assertEquals(draft,controller.getArticleById(74,admin).getBody());
        controller.getAllArticles(null,null,true);
        controller.getQualityReport(74);controller.getTaskStatus("task-id");
        controller.listKnowledgeDocuments(20);controller.getRagHotStats();
        verify(articles).getAllArticlesForAdmin();verify(articles).getQualityReport(74);
        verify(tasks).getTaskStatus("task-id");
    }
}
