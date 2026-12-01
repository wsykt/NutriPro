package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.entity.User;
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

import java.util.LinkedHashMap;
import java.util.Map;

/**
 * 个人独立饮食周报入口（2026-11-29）。
 *
 * <p>本人入口：actor 与 subject 都只由 JWT 登录态决定，请求体出现
 * actor/subject 一律 400。任务创建、查询和恢复都落到 ai_service 的
 * {@code /team/personal/weekly/runs}，不改动既有订阅投递链路。</p>
 *
 * <p>周报 run_id 只在当前账号与主体下可见；不存在、越权与无权恢复统一
 * 404 {@code RUN_NOT_FOUND}，不泄露“存在但无权”。</p>
 */
@RestController
@RequestMapping("/api/ai/team/personal/weekly")
public class PersonalWeeklyController {

    private final TeamWorkflowClient teamWorkflowClient;

    public PersonalWeeklyController(TeamWorkflowClient teamWorkflowClient) {
        this.teamWorkflowClient = teamWorkflowClient;
    }

    @PostMapping("/runs")
    public ResponseEntity<ApiResponse<Object>> start(
            @RequestBody(required = false) Map<String, Object> body,
            Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        if (body == null) {
            return WeeklyRunHttpSupport.badRequest(
                    "WEEKLY_REQUEST_INVALID", "请求体必须是 JSON 对象");
        }
        if (WeeklyRunHttpSupport.containsActor(body)) {
            return WeeklyRunHttpSupport.badRequest(ErrorCode.ACTOR_IN_REQUEST_BODY,
                    "actor/subject 由登录态提供，请求体不得指定");
        }
        Map<String, Object> payload;
        try {
            payload = WeeklyRunHttpSupport.payload(body);
        } catch (WeeklyRunHttpSupport.WeeklyRequestException e) {
            return WeeklyRunHttpSupport.badRequest(e.getCode(), e.getMessage());
        }
        int actorId = user.getUserId();
        return WeeklyRunHttpSupport.map(
                teamWorkflowClient.startWeeklyRun(actorId, actorId, payload));
    }

    @GetMapping("/runs/{runId}")
    public ResponseEntity<ApiResponse<Object>> status(
            @PathVariable("runId") String runId, Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();
        return WeeklyRunHttpSupport.map(
                teamWorkflowClient.weeklyRun(actorId, actorId, runId));
    }

    @PostMapping("/runs/{runId}/recover")
    public ResponseEntity<ApiResponse<Object>> recover(
            @PathVariable("runId") String runId, Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        int actorId = user.getUserId();
        return WeeklyRunHttpSupport.map(
                teamWorkflowClient.recoverWeeklyRun(actorId, actorId, runId));
    }

    /**
     * 周报补充说明：用户对已完成周报的明确陈述只落记忆候选，
     * 仍需用户在记忆面板确认后才成为记忆事实。
     */
    @PostMapping("/runs/{runId}/notes")
    public ResponseEntity<ApiResponse<Object>> note(
            @PathVariable("runId") String runId,
            @RequestBody(required = false) Map<String, Object> body,
            Authentication authentication) {
        User user = AuthUtil.currentUser(authentication);
        if (user == null || user.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        if (body == null) {
            return WeeklyRunHttpSupport.badRequest(
                    "WEEKLY_NOTE_INVALID", "请求体必须是 JSON 对象");
        }
        if (WeeklyRunHttpSupport.containsActor(body)) {
            return WeeklyRunHttpSupport.badRequest(ErrorCode.ACTOR_IN_REQUEST_BODY,
                    "actor/subject 由登录态提供，请求体不得指定");
        }
        Map<String, Object> payload;
        try {
            payload = WeeklyRunHttpSupport.notePayload(body);
        } catch (WeeklyRunHttpSupport.WeeklyRequestException e) {
            return WeeklyRunHttpSupport.badRequest(e.getCode(), e.getMessage());
        }
        int actorId = user.getUserId();
        return WeeklyRunHttpSupport.mapNote(
                teamWorkflowClient.addWeeklyNote(actorId, actorId, runId, payload));
    }
}
