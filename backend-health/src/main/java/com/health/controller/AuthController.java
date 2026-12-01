package com.health.controller;

import com.health.dto.ApiResponse;
import com.health.dto.LoginRequest;
import com.health.dto.RegisterRequest;
import com.health.dto.ResetPasswordRequest;
import com.health.service.AuthService;
import com.health.util.ErrorResponses;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.util.Map;

@RestController
@RequestMapping("/api/auth")
public class AuthController {

    private final AuthService authService;

    public AuthController(AuthService authService) {
        this.authService = authService;
    }

    @PostMapping("/register")
    public ResponseEntity<ApiResponse<Map<String, Object>>> register(@RequestBody RegisterRequest request) {
        try {
            Map<String, Object> result = authService.register(request);
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            return ErrorResponses.of("注册", e);
        }
    }

    @PostMapping("/login")
    public ResponseEntity<ApiResponse<Map<String, Object>>> login(@RequestBody LoginRequest request) {
        try {
            Map<String, Object> result = authService.login(request);
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            return ErrorResponses.of("登录", e);
        }
    }

    @PostMapping("/reset-password")
    public ResponseEntity<ApiResponse<Map<String, Object>>> resetPassword(@RequestBody ResetPasswordRequest request) {
        try {
            Map<String, Object> result = authService.resetPassword(request);
            return ResponseEntity.ok(ApiResponse.success(result));
        } catch (Exception e) {
            return ErrorResponses.of("重置密码", e);
        }
    }
}
