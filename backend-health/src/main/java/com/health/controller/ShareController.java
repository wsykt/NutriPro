package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.entity.User;
import com.health.security.AccessAction;
import com.health.security.AccessDenialHttp;
import com.health.security.AccessDenialReason;
import com.health.security.SubjectAccessDecision;
import com.health.service.FamilyRelationService;
import com.health.service.ProfileService;
import com.health.service.ShareService;
import com.health.util.AuthUtil;
import com.health.util.ErrorCode;
import lombok.extern.slf4j.Slf4j;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.*;

import java.util.List;
import java.util.Map;

/**
 * 健康数据分享端点（G-4 加密协作网络）。
 *
 * <p>端点分两类：</p>
 * <ul>
 *   <li><b>需登录</b>：创建 / 列表 / 撤销 —— 只有数据主人能操作；</li>
 *   <li><b>公开</b>：{@code GET /api/share/view?token=...} —— 凭令牌查看，
 *       不带 JWT。这是分享的本质：对方无需注册账号。SecurityConfig 里
 *       只对这一个路径放行。</li>
 * </ul>
 *
 * <p>错误语义刻意区分：令牌无效/撤销/过期一律 410（不是 404）——
 * "链接曾经存在但现在不可用"与"根本没有这个链接"对用户是两种不同的信息。</p>
 */
@Slf4j
@RestController
@RequestMapping("/api/share")
@CrossOrigin
public class ShareController {

    private final ShareService shareService;
    private final ProfileService profileService;
    private final FamilyRelationService familyRelationService;

    public ShareController(ShareService shareService, ProfileService profileService,
                           FamilyRelationService familyRelationService) {
        this.shareService = shareService;
        this.profileService = profileService;
        this.familyRelationService = familyRelationService;
    }

    private User extractUser(Authentication authentication) {
        return AuthUtil.currentUser(authentication, profileService);
    }

    /** 创建分享链接。body: {scopes:[...], ttl_hours:24, note:"给张医生", subjectUserId?} */
    @PostMapping
    public ResponseEntity<ApiResponse<Map<String, Object>>> create(
            Authentication authentication,
            @RequestBody(required = false) Map<String, Object> body) {
        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        try {
            List<String> scopes = null;
            Integer ttlHours = null;
            String note = null;
            Integer subjectUserId = null;
            if (body != null) {
                Object s = body.get("scopes");
                if (s instanceof List) {
                    scopes = new java.util.ArrayList<>();
                    for (Object o : (List<?>) s) scopes.add(String.valueOf(o));
                }
                if (body.get("ttl_hours") != null) {
                    ttlHours = Integer.parseInt(String.valueOf(body.get("ttl_hours")));
                }
                if (body.get("note") != null) note = String.valueOf(body.get("note"));
                if (body.get("subjectUserId") != null) {
                    subjectUserId = Integer.parseInt(String.valueOf(body.get("subjectUserId")));
                }
            }
            // 只允许分享自己的数据：subjectUserId 仅在监护人代分享时由前端显式传，
            // 且必须通过统一授权判定（docs/203，动作=EXPORT）
            int subject = current.getUserId();
            if (subjectUserId != null) {
                SubjectAccessDecision decision = AuthUtil.decide(
                        current.getUserId(), subjectUserId, AccessAction.EXPORT, familyRelationService);
                if (!decision.isAllowed()) {
                    return AuthUtil.denied(decision);
                }
                subject = decision.getSubjectId();
            }
            Map<String, Object> out = shareService.create(
                    current.getUserId(), subject, scopes, ttlHours, note);
            return ResponseEntity.ok(ApiResponse.success(out));
        } catch (ShareService.ShareInvalidException e) {
            return ResponseEntity.badRequest()
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), e.getMessage()));
        } catch (Exception e) {
            log.warn("创建分享失败: {}", e.getMessage());
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(), "创建分享失败"));
        }
    }

    /** 公开查看（凭令牌，无需登录）。 */
    @GetMapping("/view")
    public ResponseEntity<ApiResponse<Map<String, Object>>> view(
            @RequestParam(name = "token", required = false) String token) {
        try {
            return ResponseEntity.ok(ApiResponse.success(shareService.view(token)));
        } catch (ShareService.ShareAccessDeniedException e) {
            // 链接本身有效、但分享者已无权分享：403（授权查询不可用时 503），
            // 带 errorCode 与 410 的"链接不可用"区分开。
            log.warn("读取分享被拒 [{}]: shareReason={}",
                    AccessDenialHttp.errorCode(e.getReason()), e.getReason());
            if (e.getReason() == AccessDenialReason.LOOKUP_UNAVAILABLE) {
                return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
                        .body(ApiResponse.error(HttpStatus.SERVICE_UNAVAILABLE.value(),
                                ErrorCode.AUTH_CHECK_UNAVAILABLE, e.getMessage()));
            }
            return ResponseEntity.status(HttpStatus.FORBIDDEN)
                    .body(ApiResponse.error(HttpStatus.FORBIDDEN.value(),
                            AccessDenialHttp.errorCode(e.getReason()), e.getMessage()));
        } catch (ShareService.ShareInvalidException e) {
            // 410 Gone：链接曾存在但已不可用（与 404 语义区分）
            return ResponseEntity.status(HttpStatus.GONE)
                    .body(ApiResponse.error(HttpStatus.GONE.value(), e.getMessage()));
        } catch (Exception e) {
            log.warn("查看分享失败: {}", e.getMessage());
            return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
                    .body(ApiResponse.error(HttpStatus.INTERNAL_SERVER_ERROR.value(), "查看分享失败"));
        }
    }

    /** 我创建的分享列表（不含令牌）。 */
    @GetMapping("/my")
    public ResponseEntity<ApiResponse<List<Map<String, Object>>>> my(Authentication authentication) {
        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        return ResponseEntity.ok(ApiResponse.success(shareService.listMine(current.getUserId())));
    }

    /** 撤销分享（仅创建者）。 */
    @DeleteMapping("/{id}")
    public ResponseEntity<ApiResponse<Map<String, Object>>> revoke(
            Authentication authentication, @PathVariable("id") Integer id) {
        User current = extractUser(authentication);
        if (current == null || current.getUserId() == null) {
            return AuthUtil.unauthorized();
        }
        try {
            return ResponseEntity.ok(ApiResponse.success(
                    shareService.revoke(current.getUserId(), id)));
        } catch (ShareService.ShareInvalidException e) {
            return ResponseEntity.badRequest()
                    .body(ApiResponse.error(HttpStatus.BAD_REQUEST.value(), e.getMessage()));
        }
    }
}
