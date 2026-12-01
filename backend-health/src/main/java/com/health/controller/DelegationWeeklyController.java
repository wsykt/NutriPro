package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.entity.User;
import com.health.security.AccessAction;
import com.health.security.DelegationGrant;
import com.health.service.DelegationService;
import com.health.service.TeamWorkflowClient;
import com.health.util.AuthUtil;
import com.health.util.ErrorCode;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.Map;

/**
 * 家属代管下的个人周报入口（2026-11-29）。
 *
 * <p>与本人入口的区别：URL 只认 relationId，subject 由
 * {@link DelegationService#requireGrant} 从关系行推导，不接受请求体或
 * 查询参数自报。创建、查询、恢复每次都重新判定当前授权；关系撤销、
 * 过期或动作越界都会在调 ai_service 之前失败。</p>
 *
 * <p>周报是只读派生任务，统一使用 {@link AccessAction#READ}；它不写餐次、
 * 不写报告订阅，也不触发投递。</p>
 */
@RestController
@RequestMapping("/api/delegation")
public class DelegationWeeklyController {

    private final DelegationService delegationService;
    private final TeamWorkflowClient teamWorkflowClient;

    public DelegationWeeklyController(DelegationService delegationService,
                                      TeamWorkflowClient teamWorkflowClient) {
        this.delegationService = delegationService;
        this.teamWorkflowClient = teamWorkflowClient;
    }

    @PostMapping("/{relationId}/weekly/runs")
    public ResponseEntity<ApiResponse<Object>> start(
            @PathVariable("relationId") Integer relationId,
            @RequestBody(required = false) Map<String, Object> body,
            Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        DelegationGrant grant = delegationService.requireGrant(
                user.getUserId(), relationId, AccessAction.READ);
        if (body == null) {
            return WeeklyRunHttpSupport.badRequest(
                    "WEEKLY_REQUEST_INVALID", "请求体必须是 JSON 对象");
        }
        if (WeeklyRunHttpSupport.containsActor(body)) {
            return WeeklyRunHttpSupport.badRequest(ErrorCode.ACTOR_IN_REQUEST_BODY,
                    "actor/subject 由服务端授权提供，请求体不得指定");
        }
        Map<String, Object> payload;
        try {
            payload = WeeklyRunHttpSupport.payload(body);
        } catch (WeeklyRunHttpSupport.WeeklyRequestException e) {
            return WeeklyRunHttpSupport.badRequest(e.getCode(), e.getMessage());
        }
        return WeeklyRunHttpSupport.map(teamWorkflowClient.startWeeklyRun(
                user.getUserId(), grant.getWardId(), payload));
    }

    @GetMapping("/{relationId}/weekly/runs/{runId}")
    public ResponseEntity<ApiResponse<Object>> status(
            @PathVariable("relationId") Integer relationId,
            @PathVariable("runId") String runId,
            Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        DelegationGrant grant = delegationService.requireGrant(
                user.getUserId(), relationId, AccessAction.READ);
        return WeeklyRunHttpSupport.map(teamWorkflowClient.weeklyRun(
                user.getUserId(), grant.getWardId(), runId));
    }

    @PostMapping("/{relationId}/weekly/runs/{runId}/recover")
    public ResponseEntity<ApiResponse<Object>> recover(
            @PathVariable("relationId") Integer relationId,
            @PathVariable("runId") String runId,
            Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        DelegationGrant grant = delegationService.requireGrant(
                user.getUserId(), relationId, AccessAction.READ);
        return WeeklyRunHttpSupport.map(teamWorkflowClient.recoverWeeklyRun(
                user.getUserId(), grant.getWardId(), runId));
    }

    /**
     * 代管人补充周报说明：只在被监护人主体下落记忆候选，仍需本人确认。
     * 这是写入主体候选的操作，按 WRITE 判定授权，不沿用只读的 READ。
     */
    @PostMapping("/{relationId}/weekly/runs/{runId}/notes")
    public ResponseEntity<ApiResponse<Object>> note(
            @PathVariable("relationId") Integer relationId,
            @PathVariable("runId") String runId,
            @RequestBody(required = false) Map<String, Object> body,
            Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        DelegationGrant grant = delegationService.requireGrant(
                user.getUserId(), relationId, AccessAction.WRITE);
        if (body == null) {
            return WeeklyRunHttpSupport.badRequest(
                    "WEEKLY_NOTE_INVALID", "请求体必须是 JSON 对象");
        }
        if (WeeklyRunHttpSupport.containsActor(body)) {
            return WeeklyRunHttpSupport.badRequest(ErrorCode.ACTOR_IN_REQUEST_BODY,
                    "actor/subject 由服务端授权提供，请求体不得指定");
        }
        Map<String, Object> payload;
        try {
            payload = WeeklyRunHttpSupport.notePayload(body);
        } catch (WeeklyRunHttpSupport.WeeklyRequestException e) {
            return WeeklyRunHttpSupport.badRequest(e.getCode(), e.getMessage());
        }
        return WeeklyRunHttpSupport.mapNote(teamWorkflowClient.addWeeklyNote(
                user.getUserId(), grant.getWardId(), runId, payload));
    }
}
