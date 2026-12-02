package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.entity.FamilyRelation;
import com.health.entity.User;
import com.health.service.DelegationService;
import com.health.service.FamilyRelationService;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.*;

import java.util.List;
import java.util.Map;
import com.health.util.AuthUtil;
import com.health.util.ErrorResponses;

@RestController
@RequestMapping("/api/relation")
public class FamilyRelationController {

    private final FamilyRelationService relationService;
    private final DelegationService delegationService;

    public FamilyRelationController(FamilyRelationService relationService,
                                    DelegationService delegationService) {
        this.relationService = relationService;
        this.delegationService = delegationService;
    }

    @PostMapping("/add")
    public ResponseEntity<ApiResponse<FamilyRelation>> addRelation(
            Authentication authentication,
            @RequestBody Map<String, String> request) {
        User user = extractUser(authentication);
        if (user == null) return AuthUtil.unauthorized();
        try {
            FamilyRelation r = relationService.addRelation(user.getUserId(), request.get("wardUsername"));
            return ResponseEntity.ok(ApiResponse.success("邀请已发出，等待对方确认", r));
        } catch (RuntimeException e) {
            return ErrorResponses.of("添加亲属关系", e);
        }
    }

    @PostMapping("/confirm/{relationId}")
    public ResponseEntity<ApiResponse<FamilyRelation>> confirmRelation(
            Authentication authentication,
            @PathVariable(name = "relationId") Integer relationId) {
        User user = extractUser(authentication);
        if (user == null) return AuthUtil.unauthorized();
        try {
            FamilyRelation r = relationService.confirmRelation(user.getUserId(), relationId);
            return ResponseEntity.ok(ApiResponse.success("已确认亲属关系", r));
        } catch (RuntimeException e) {
            return ErrorResponses.of("确认亲属关系", e);
        }
    }

    @PostMapping("/reject/{relationId}")
    public ResponseEntity<ApiResponse<FamilyRelation>> rejectRelation(
            Authentication authentication,
            @PathVariable(name = "relationId") Integer relationId) {
        User user = extractUser(authentication);
        if (user == null) return AuthUtil.unauthorized();
        try {
            FamilyRelation r = relationService.rejectRelation(user.getUserId(), relationId);
            return ResponseEntity.ok(ApiResponse.success("已拒绝", r));
        } catch (RuntimeException e) {
            return ErrorResponses.of("拒绝亲属关系", e);
        }
    }

    @GetMapping("/my-wards")
    public ResponseEntity<ApiResponse<List<FamilyRelation>>> getMyWards(Authentication authentication) {
        User user = extractUser(authentication);
        if (user == null) return AuthUtil.unauthorized();
        return ResponseEntity.ok(ApiResponse.success(relationService.getMyWards(user.getUserId())));
    }

    @GetMapping("/my-guardians")
    public ResponseEntity<ApiResponse<List<FamilyRelation>>> getMyGuardians(Authentication authentication) {
        User user = extractUser(authentication);
        if (user == null) return AuthUtil.unauthorized();
        return ResponseEntity.ok(ApiResponse.success(relationService.getMyGuardians(user.getUserId())));
    }

    @GetMapping("/pending-invitations")
    public ResponseEntity<ApiResponse<List<FamilyRelation>>> getPendingInvitations(Authentication authentication) {
        User user = extractUser(authentication);
        if (user == null) return AuthUtil.unauthorized();
        return ResponseEntity.ok(ApiResponse.success(relationService.getPendingInvitations(user.getUserId())));
    }

    @DeleteMapping("/{relationId}")
    public ResponseEntity<ApiResponse<Void>> deleteRelation(
            Authentication authentication,
            @PathVariable(name = "relationId") Integer relationId) {
        User user = extractUser(authentication);
        if (user == null) return AuthUtil.unauthorized();
        try {
            // 走 DelegationService.revoke：与 /api/delegation/{id}/revoke 同一套
            // 幂等撤销 + SQLite 写锁退避重试（docs/333 SEC-05）。
            delegationService.revoke(user.getUserId(), relationId);
            // 2026-11-14 起解除关系是"写终态"而非物理删除，撤销即时生效（docs/203）。
            // 前端提示语建议由"已删除"调整为"已解除代管"（本包只记录，不改前端）。
            return ResponseEntity.ok(ApiResponse.success("关系已解除", null));
        } catch (RuntimeException e) {
            return ErrorResponses.of("删除亲属关系", e);
        }
    }

    private User extractUser(Authentication authentication) {
        return AuthUtil.currentUser(authentication);
    }
}
