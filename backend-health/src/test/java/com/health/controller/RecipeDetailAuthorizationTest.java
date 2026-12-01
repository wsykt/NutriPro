package com.health.controller;
import com.health.entity.User;
import com.health.service.RecipeService;
import com.health.service.FamilyRelationService;
import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.Authentication;
import org.springframework.web.server.ResponseStatusException;
import java.util.*;
import static org.mockito.Mockito.*;
import static org.junit.jupiter.api.Assertions.*;
class RecipeDetailAuthorizationTest {
    private final RecipeService recipes=mock(RecipeService.class);
    private final FamilyRelationService family=mock(FamilyRelationService.class);
    private RecipeController controller() {
        RecipeController c=new RecipeController();
        ReflectionTestUtils.setField(c,"recipeService",recipes);
        ReflectionTestUtils.setField(c,"familyRelationService",family);
        when(recipes.getRecipeWithSubstitution(anyInt(),any())).thenReturn(Collections.singletonMap("recipe", "public"));
        return c;
    }
    private Authentication auth(int id) {
        User user=new User(); user.setUserId(id);
        return new UsernamePasswordAuthenticationToken(user,"unused",Collections.emptyList());
    }
    @Test void publicWithoutPersonalizationRemainsAvailable() {
        assertEquals(200,controller().getRecipeDetail(1,null,null).getStatusCodeValue());
        verify(recipes).getRecipeWithSubstitution(1,null);
    }
    @Test void anonymousCannotGuessAUserId() {
        RecipeController c=controller();
        assertEquals(401,assertThrows(ResponseStatusException.class,()->c.getRecipeDetail(1,9,null)).getStatus().value());
        verify(recipes,never()).getRecipeWithSubstitution(anyInt(),any());
    }
    @Test void unrelatedUserCannotReadAllergyDerivedResponse() {
        RecipeController c=controller();
        // 2026-11-14 起越权统一抛 SubjectAccessDeniedException（带原因），
        // 由全局异常处理器映射为 403 + SUBJECT_NOT_RELATED（docs/203）
        com.health.security.SubjectAccessDeniedException ex = assertThrows(
                com.health.security.SubjectAccessDeniedException.class,
                () -> c.getRecipeDetail(1,9,auth(7)));
        assertEquals(com.health.security.AccessDenialReason.NOT_RELATED, ex.getReason());
        verify(recipes,never()).getRecipeWithSubstitution(anyInt(),any());
    }
    @Test void selfAndConfirmedGuardianAreAllowed() {
        RecipeController c=controller();
        assertEquals(200,c.getRecipeDetail(1,7,auth(7)).getStatusCodeValue());
        when(family.isConfirmedGuardian(7,9)).thenReturn(true);
        assertEquals(200,c.getRecipeDetail(1,9,auth(7)).getStatusCodeValue());
        verify(recipes).getRecipeWithSubstitution(1,9);
    }
}
