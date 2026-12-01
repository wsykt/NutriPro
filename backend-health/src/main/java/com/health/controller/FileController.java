package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.entity.User;
import com.health.service.FileService;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.multipart.MultipartFile;
import com.health.util.AuthUtil;

/**
 * 文件上传控制器
 * 提供用户头像上传接口 POST /api/file/uploadAvatar
 */
@RestController
@RequestMapping("/api/file")
public class FileController {

    private static final Logger log = LoggerFactory.getLogger(FileController.class);

    private final FileService fileService;

    public FileController(FileService fileService) {
        this.fileService = fileService;
    }

    /**
     * 用户头像上传接口
     *
     * <p>安全说明：头像归属以当前登录用户为准，忽略客户端传入的 userId，
     * 防止越权覆盖/删除他人头像（IDOR）。</p>
     *
     * @param avatar 头像图片（MultipartFile）
     * @param authentication 当前登录用户（Spring Security 注入）
     * @return ApiResponse.data = 头像访问 URL
     */
    @PostMapping("/uploadAvatar")
    public ResponseEntity<ApiResponse<String>> uploadAvatar(
            @RequestParam("avatar") MultipartFile avatar,
            @RequestParam(value = "userId", required = false) Integer ignoredClientUserId,
            Authentication authentication
    ) {
        User user = extractUser(authentication);
        if (user == null) {
            // 未登录必须 HTTP 401：此前返回裸 ApiResponse，body code=401 但 HTTP 200，
            // 与其它 Controller 口径不一致（前端跳登录只看状态码时会漏判）。
            return AuthUtil.unauthorized();
        }
        try {
            return ResponseEntity.ok(fileService.uploadAvatar(avatar, user.getUserId()));
        } catch (Exception e) {
            log.error("头像上传异常: userId={}, error={}", user.getUserId(), e.getMessage(), e);
            // 保持原有行为差异：该分支仍返回 HTTP 200 + body code 500（不在本轮范围）
            return ResponseEntity.ok(ApiResponse.error(500, "服务器内部错误：头像上传失败"));
        }
    }

    private User extractUser(Authentication authentication) {
        return AuthUtil.currentUser(authentication);
    }
}
