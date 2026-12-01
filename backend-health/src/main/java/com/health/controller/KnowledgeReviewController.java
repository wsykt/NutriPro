package com.health.controller;

import com.health.service.AiChatClientService;
import org.springframework.http.ResponseEntity;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.*;
import java.net.URLEncoder;
import java.io.UnsupportedEncodingException;
import java.util.LinkedHashMap;
import java.util.Map;

/** Read-only review preparation; never calls live ingestion or approval endpoints. */
@RestController
@RequestMapping("/api/admin/knowledge/review-batches")
@PreAuthorize("hasRole('ADMIN')")
public class KnowledgeReviewController {
    private final AiChatClientService ai;
    public KnowledgeReviewController(AiChatClientService ai) { this.ai = ai; }

    @GetMapping
    public ResponseEntity<Map<String,Object>> browse(
            @RequestParam(name="page",defaultValue="0") int page,
            @RequestParam(name="size",defaultValue="12") int size,
            @RequestParam(name="q",defaultValue="") String query,
            @RequestParam(name="status",defaultValue="") String status,
            @RequestParam(name="kind",defaultValue="") String kind,
            @RequestParam(name="document_class",defaultValue="") String documentClass) {
        if (page < 0 || size < 1 || size > 50 || query.length() > 80 || kind.length() > 40
                || !documentClass.matches("|national_food_guidance|group_standard|action_report|unclassified")
                || !status.matches("|pending_review|approved|rejected|retired")) {
            Map<String,Object> error = new LinkedHashMap<>();
            error.put("code",400); error.put("message","筛选或分页参数无效");
            return ResponseEntity.badRequest().body(error);
        }
        return forward("/knowledge/review-batches?page=" + page + "&size=" + size
                + "&q=" + encode(query) + "&status=" + encode(status) + "&kind=" + encode(kind) + "&document_class=" + encode(documentClass));
    }

    @GetMapping("/{entryId}")
    public ResponseEntity<Map<String,Object>> detail(@PathVariable("entryId") String entryId) {
        return forward("/knowledge/review-batches/" + encode(entryId));
    }

    private ResponseEntity<Map<String,Object>> forward(String path) {
        Map<String,Object> result = ai.getForEncodedMap(path,"待审知识读取");
        if (result == null || result.containsKey("error") || !Integer.valueOf(200).equals(result.get("code"))
                || !(result.get("data") instanceof Map)) {
            Map<String,Object> error = new LinkedHashMap<>();
            error.put("code",502); error.put("message","待审知识服务暂不可用，请确认Java与AI服务均已更新");
            return ResponseEntity.status(502).body(error);
        }
        return ResponseEntity.ok(result);
    }

    private static String encode(String value) {
        try { return URLEncoder.encode(value,"UTF-8"); }
        catch (UnsupportedEncodingException ex) { throw new IllegalStateException(ex); }
    }
}
