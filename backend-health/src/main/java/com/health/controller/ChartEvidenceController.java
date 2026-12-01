package com.health.controller;

import com.health.service.ChartEvidenceService;
import org.springframework.http.HttpHeaders;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.*;

import java.util.LinkedHashMap;
import java.util.Map;

/**
 * 图表证据与候选引用的接口（docs/174）。
 *
 * <p>全部 ADMIN。注册证据、附加引用、撤回都是**显式动作**，
 * 不存在"自动更新到最新版本"的路径。</p>
 */
@RestController
@PreAuthorize("hasRole('ADMIN')")
public class ChartEvidenceController {

    private final ChartEvidenceService service;

    public ChartEvidenceController(ChartEvidenceService service) {
        this.service = service;
    }

    /** 注册证据包（含图表资源 base64）。服务端会重算资源摘要。 */
    @PostMapping("/api/charts/evidence")
    public Map<String, Object> register(@RequestBody Map<String, Object> body) {
        return service.register(body);
    }

    /** 撤回某一份证据。撤回后引用它的候选会被阻断。 */
    @PostMapping("/api/charts/{chartId}/{digest}/revoke")
    public Map<String, Object> revoke(@PathVariable String chartId, @PathVariable String digest) {
        return service.revoke(chartId, digest);
    }

    /** 把图表附加到候选 —— 更新图表也走这里，属于显式操作。 */
    @PostMapping("/api/articles/{articleId}/candidates/{candidateId}/chart")
    public Map<String, Object> attach(@PathVariable Integer articleId,
                                      @PathVariable Integer candidateId,
                                      @RequestBody Map<String, Object> body) {
        String chartId = String.valueOf(body.get("chartId"));
        String digest = String.valueOf(body.get("evidenceDigest"));
        Object expectedVersion = body.get("evidenceVersion");
        return service.attach(candidateId, chartId, digest,
                expectedVersion == null ? null : String.valueOf(expectedVersion));
    }

    /** 候选详情里的图表块：图注、未核状态、来源都在这里。 */
    @GetMapping("/api/articles/{articleId}/candidates/{candidateId}/chart")
    public Map<String, Object> view(@PathVariable Integer articleId,
                                    @PathVariable Integer candidateId) {
        return service.view(candidateId,
                "/api/articles/" + articleId + "/candidates/" + candidateId);
    }

    /** 图表资源。证据不可用时这里也拿不到图。 */
    @GetMapping("/api/articles/{articleId}/candidates/{candidateId}/chart/asset")
    public ResponseEntity<byte[]> asset(@PathVariable Integer articleId,
                                        @PathVariable Integer candidateId,
                                        @RequestParam String chartId) {
        byte[] bytes = service.asset(candidateId, chartId);
        HttpHeaders headers = new HttpHeaders();
        headers.setContentType(MediaType.IMAGE_PNG);
        headers.setCacheControl("no-store");
        return new ResponseEntity<byte[]>(bytes, headers, org.springframework.http.HttpStatus.OK);
    }

    /** 导出候选：图、图注、来源一起带走。 */
    @GetMapping(value = "/api/articles/{articleId}/candidates/{candidateId}/export",
            produces = MediaType.TEXT_HTML_VALUE)
    public ResponseEntity<String> export(@PathVariable Integer articleId,
                                         @PathVariable Integer candidateId,
                                         @RequestParam(required = false) String title) {
        String html = service.exportHtml(candidateId,
                title == null ? "候选文章导出" : title);
        HttpHeaders headers = new HttpHeaders();
        headers.setContentType(new MediaType("text", "html", java.nio.charset.StandardCharsets.UTF_8));
        return new ResponseEntity<String>(html, headers, org.springframework.http.HttpStatus.OK);
    }

    /** 证据版本列表，仅用于排查"有没有新版本"。 */
    @GetMapping("/api/charts/{chartId}/versions")
    public Map<String, Object> versions(@PathVariable String chartId) {
        Map<String, Object> result = new LinkedHashMap<String, Object>();
        result.put("chartId", chartId);
        result.put("note", "存在新版本不代表旧引用失效；更新图表须显式 attach");
        return result;
    }
}
