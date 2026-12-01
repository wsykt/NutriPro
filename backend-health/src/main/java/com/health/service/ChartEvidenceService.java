package com.health.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.health.entity.CandidateChartRef;
import com.health.entity.ChartEvidence;
import com.health.repository.CandidateChartRefRepository;
import com.health.repository.ChartEvidenceRepository;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.*;

/**
 * 图表证据与候选引用的服务层（docs/174）。
 *
 * <p>三条规则：</p>
 * <ol>
 *   <li><b>固定引用</b>：候选存 {@code chartId + evidenceDigest}，不存"最新版本"。</li>
 *   <li><b>新版本不影响旧引用</b>：只要旧记录还在、摘要一致、未被撤回，旧候选继续有效。</li>
 *   <li><b>异常必须阻断</b>：记录缺失、摘要不符、资源不符、已撤回 —— 明确返回阻断原因，
 *       绝不"找不到就换一张"。更新图表只能显式重新 attach。</li>
 * </ol>
 */
@Service
public class ChartEvidenceService {

    public static final String STATUS_ACTIVE = "active";
    public static final String STATUS_REVOKED = "revoked";

    public static final String OK = "ok";
    public static final String EVIDENCE_MISSING = "evidence_missing";
    public static final String EVIDENCE_REVOKED = "evidence_revoked";
    public static final String PAYLOAD_TAMPERED = "payload_tampered";
    public static final String ASSET_MISMATCH = "asset_mismatch";

    private final ChartEvidenceRepository evidenceRepo;
    private final CandidateChartRefRepository refRepo;
    private final ObjectMapper mapper = new ObjectMapper();

    public ChartEvidenceService(ChartEvidenceRepository evidenceRepo,
                                CandidateChartRefRepository refRepo) {
        this.evidenceRepo = evidenceRepo;
        this.refRepo = refRepo;
    }

    // ------------------------------------------------------------ 注册证据

    /**
     * 注册一份证据包。**显式动作**，不会被自动触发。
     *
     * <p>请求体：{@code {payload: {...}, assetBase64: "..."}}。
     * 服务端会重算资源摘要，与证据包里声明的 {@code chart.png.sha256} 比对，
     * 不一致直接拒绝 —— 这是"服务端检查图表资源摘要"的落点。</p>
     */
    @Transactional
    public Map<String, Object> register(Map<String, Object> body) {
        Object payloadObj = body.get("payload");
        if (!(payloadObj instanceof Map)) {
            throw new IllegalArgumentException("缺少 payload");
        }
        @SuppressWarnings("unchecked")
        Map<String, Object> payload = (Map<String, Object>) payloadObj;

        String chartId = str(payload.get("chartId"));
        String digest = str(payload.get("evidenceDigest"));
        String version = str(payload.get("evidenceVersion"));
        if (chartId.isEmpty() || digest.isEmpty()) {
            throw new IllegalArgumentException("证据包缺少 chartId 或 evidenceDigest");
        }

        String declaredAsset = nested(payload, "chart", "png", "sha256");
        String assetBase64 = str(body.get("assetBase64"));
        if (assetBase64.isEmpty()) {
            throw new IllegalArgumentException("缺少 assetBase64");
        }
        byte[] asset = Base64.getDecoder().decode(assetBase64);
        String actualAsset = sha256(asset);
        if (!actualAsset.equalsIgnoreCase(declaredAsset)) {
            throw new IllegalArgumentException(
                    "资源摘要不符：声明 " + declaredAsset + " 实际 " + actualAsset);
        }

        String payloadJson;
        try {
            payloadJson = mapper.writeValueAsString(payload);
        } catch (Exception e) {
            throw new IllegalArgumentException("证据包无法序列化：" + e.getMessage());
        }
        String payloadSha = sha256(payloadJson.getBytes(StandardCharsets.UTF_8));

        Optional<ChartEvidence> existing =
                evidenceRepo.findByChartIdAndEvidenceDigest(chartId, digest);
        if (existing.isPresent()) {
            // 不可变性：同一 (chartId, digest) 只能对应一份内容。
            // 载荷或资源不同 → 拒绝覆盖，而不是"后写的赢"。
            ChartEvidence row = existing.get();
            boolean samePayload = payloadSha.equals(row.getPayloadSha256());
            boolean sameAsset = actualAsset.equalsIgnoreCase(row.getChartAssetSha256());
            if (!samePayload || !sameAsset) {
                throw new IllegalStateException(
                        "证据不可变性冲突：同一 digest 已登记但内容不同（载荷一致=" + samePayload
                                + "，资源一致=" + sameAsset + "），拒绝覆盖");
            }
            Map<String, Object> result = new LinkedHashMap<String, Object>();
            result.put("status", "already_registered");
            result.put("chartId", chartId);
            result.put("evidenceDigest", digest);
            result.put("evidenceVersion", row.getEvidenceVersion());
            result.put("assetSha256", row.getChartAssetSha256());
            return result;
        }

        ChartEvidence row = new ChartEvidence();
        row.setChartId(chartId);
        row.setEvidenceDigest(digest);
        row.setEvidenceVersion(version.isEmpty() ? "unknown" : version);
        row.setPayloadJson(payloadJson);
        row.setPayloadSha256(payloadSha);
        row.setChartAssetSha256(actualAsset);
        row.setChartAsset(asset);
        row.setStatus(STATUS_ACTIVE);
        row.setCreatedAt(now());
        evidenceRepo.save(row);

        Map<String, Object> result = new LinkedHashMap<String, Object>();
        result.put("status", "registered");
        result.put("chartId", chartId);
        result.put("evidenceDigest", digest);
        result.put("evidenceVersion", row.getEvidenceVersion());
        result.put("assetSha256", actualAsset);
        return result;
    }

    /** 撤回某一份证据。撤回后引用它的候选会被阻断。 */
    @Transactional
    public Map<String, Object> revoke(String chartId, String digest) {
        ChartEvidence row = evidenceRepo.findByChartIdAndEvidenceDigest(chartId, digest)
                .orElseThrow(() -> new IllegalArgumentException("证据不存在"));
        row.setStatus(STATUS_REVOKED);
        evidenceRepo.save(row);
        Map<String, Object> result = new LinkedHashMap<String, Object>();
        result.put("status", STATUS_REVOKED);
        result.put("chartId", chartId);
        result.put("evidenceDigest", digest);
        return result;
    }

    // ------------------------------------------------------------ 解析与校验

    /**
     * 解析固定引用，返回 {@code status} 与证据行。
     *
     * <p>注意：**只看传入的 digest**，不查"最新版本"。
     * 上游出了新证据，这里依然返回旧记录。</p>
     */
    public Resolved resolve(String chartId, String digest) {
        Optional<ChartEvidence> found =
                evidenceRepo.findByChartIdAndEvidenceDigest(chartId, digest);
        if (!found.isPresent()) {
            return new Resolved(EVIDENCE_MISSING, null);
        }
        ChartEvidence row = found.get();
        if (!STATUS_ACTIVE.equals(row.getStatus())) {
            return new Resolved(EVIDENCE_REVOKED, row);
        }
        // 载荷完整性：存储的 JSON 重新算一次摘要
        String recomputed = sha256(row.getPayloadJson().getBytes(StandardCharsets.UTF_8));
        if (row.getPayloadSha256() != null && !row.getPayloadSha256().equals(recomputed)) {
            return new Resolved(PAYLOAD_TAMPERED, row);
        }
        // 资源完整性
        String assetSha = sha256(row.getChartAsset());
        if (!assetSha.equalsIgnoreCase(row.getChartAssetSha256())) {
            return new Resolved(ASSET_MISMATCH, row);
        }
        return new Resolved(OK, row);
    }

    public static class Resolved {
        public final String status;
        public final ChartEvidence evidence;

        Resolved(String status, ChartEvidence evidence) {
            this.status = status;
            this.evidence = evidence;
        }

        public boolean ok() {
            return OK.equals(status);
        }
    }

    // ------------------------------------------------------------ 候选引用

    /** 把图表附加到候选。**显式操作**，同一 (候选, 图) 重复 attach 会覆盖为新的固定引用。 */
    @Transactional
    public Map<String, Object> attach(Integer candidateId, String chartId, String digest) {
        return attach(candidateId, chartId, digest, null);
    }

    /**
     * 附加引用，并核对调用方声明的版本是否与固定证据一致。
     *
     * <p>{@code expectedVersion} 非空时必须与解析到的证据版本相同 ——
     * 防止"以为引用的是 v1、实际存的是 v2"。</p>
     */
    @Transactional
    public Map<String, Object> attach(Integer candidateId, String chartId, String digest,
                                      String expectedVersion) {
        Resolved resolved = resolve(chartId, digest);
        if (!resolved.ok()) {
            throw new IllegalStateException("证据不可用：" + resolved.status);
        }
        String actualVersion = resolved.evidence.getEvidenceVersion();
        if (expectedVersion != null && !expectedVersion.trim().isEmpty()
                && !expectedVersion.trim().equals(actualVersion)) {
            throw new IllegalStateException(
                    "版本不一致：声明 " + expectedVersion + "，固定证据为 " + actualVersion);
        }
        CandidateChartRef ref = refRepo.findByCandidateIdAndChartId(candidateId, chartId)
                .orElseGet(CandidateChartRef::new);
        ref.setCandidateId(candidateId);
        ref.setChartId(chartId);
        ref.setEvidenceDigest(digest);
        ref.setEvidenceVersion(resolved.evidence.getEvidenceVersion());
        ref.setCreatedAt(now());
        refRepo.save(ref);

        Map<String, Object> result = new LinkedHashMap<String, Object>();
        result.put("status", "attached");
        result.put("candidateId", candidateId);
        result.put("chartId", chartId);
        result.put("evidenceDigest", digest);
        result.put("evidenceVersion", ref.getEvidenceVersion());
        return result;
    }

    /**
     * 候选详情里的图表块。
     *
     * <p>返回 {@code blocked=true} 时**不含图表数据**，前端只能显示"证据不可用"，
     * 拿不到图去渲染。</p>
     */
    public Map<String, Object> view(Integer candidateId, String basePath) {
        List<CandidateChartRef> refs = refRepo.findByCandidateIdOrderByIdAsc(candidateId);
        List<Map<String, Object>> blocks = new ArrayList<Map<String, Object>>();
        for (CandidateChartRef ref : refs) {
            Resolved resolved = resolve(ref.getChartId(), ref.getEvidenceDigest());
            Map<String, Object> block = new LinkedHashMap<String, Object>();
            block.put("chartId", ref.getChartId());
            block.put("evidenceDigest", ref.getEvidenceDigest());
            block.put("evidenceVersion", ref.getEvidenceVersion());
            block.put("attachedAt", ref.getCreatedAt());
            block.put("status", resolved.status);
            block.put("blocked", !resolved.ok());

            if (resolved.ok()) {
                Map<String, Object> payload = readPayload(resolved.evidence);
                block.put("caption", payload.get("caption"));
                block.put("unknowns", payload.get("unknowns"));
                block.put("records", payload.get("records"));
                block.put("source", payload.get("source"));
                block.put("selection", payload.get("selection"));
                block.put("wordingGuard", payload.get("wordingGuard"));
                block.put("assetUrl", basePath + "/chart/asset?chartId=" + ref.getChartId());
                block.put("assetSha256", resolved.evidence.getChartAssetSha256());
                // 仅作提示：有新版本不代表旧引用失效
                int others = evidenceRepo.findByChartIdOrderByIdDesc(ref.getChartId()).size() - 1;
                block.put("otherVersionsExist", Math.max(others, 0));
                block.put("note", "存在新证据版本，不代表本引用失效；更新图表须显式操作");
            } else {
                block.put("reason", reasonText(resolved.status));
            }
            blocks.add(block);
        }
        Map<String, Object> result = new LinkedHashMap<String, Object>();
        result.put("candidateId", candidateId);
        result.put("charts", blocks);
        result.put("chartCount", blocks.size());
        return result;
    }

    public byte[] asset(Integer candidateId, String chartId) {
        CandidateChartRef ref = refRepo.findByCandidateIdAndChartId(candidateId, chartId)
                .orElseThrow(() -> new IllegalArgumentException("该候选未引用此图表"));
        Resolved resolved = resolve(ref.getChartId(), ref.getEvidenceDigest());
        if (!resolved.ok()) {
            throw new IllegalStateException("证据不可用：" + resolved.status);
        }
        return resolved.evidence.getChartAsset();
    }

    // ------------------------------------------------------------ 导出

    /** 导出候选：图、图注、来源一起带走；证据不可用则不导出图。 */
    public String exportHtml(Integer candidateId, String title) {
        List<CandidateChartRef> refs = refRepo.findByCandidateIdOrderByIdAsc(candidateId);
        StringBuilder sb = new StringBuilder();
        sb.append("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">")
          .append("<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">")
          .append("<title>").append(esc(title)).append("</title>")
          .append("<style>body{margin:0;padding:28px 20px;background:#f6f8f7;color:#1f2d29;")
          .append("font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','Noto Sans SC',sans-serif;line-height:1.8}")
          .append("article{max-width:760px;margin:0 auto;background:#fff;border:1px solid #e2e8e4;")
          .append("border-radius:12px;padding:30px 34px}h1{font-size:20px;margin:0 0 14px}")
          .append("figure{margin:22px 0}.chart-frame{border:1px solid #e2e8e4;border-radius:10px;")
          .append("padding:8px;overflow-x:auto}.chart-frame img{display:block;width:100%;height:auto}")
          .append("figcaption{margin-top:8px;font-size:12px;color:#5a6b66}figcaption p{margin:0 0 3px}")
          .append("table{width:100%;border-collapse:collapse;font-size:11px;margin-top:8px}")
          .append("th,td{padding:5px 6px;border-bottom:1px solid #eef2f0;text-align:left}")
          .append(".blocked{padding:18px;border:1px dashed #d9a4a4;border-radius:10px;")
          .append("background:#fdf4f4;text-align:center;color:#a33;font-size:13px}")
          .append("@media(max-width:640px){.chart-frame img{min-width:560px}}</style></head><body><article>")
          .append("<h1>").append(esc(title)).append("</h1>");

        if (refs.size() > 1) {
            sb.append("<div style=\"background:#fff2ee;border:1px solid #e9bdb0;color:#8a3b22;"
                      + "border-radius:8px;padding:12px 16px;margin:0 0 18px;font-size:13px;"
                      + "line-height:1.8\"><strong>跨來源並列展示 · 不可定量比較</strong><br>"
                      + "本候選含多張獨立來源圖表，各自固定引用自己的證據版本；"
                      + "食物身份、可食部口徑與方法綁定尚未對齊。"
                      + "不取平均、不取最高、不取差值、不合併補值。"
                      + "</div>");
        }

        for (CandidateChartRef ref : refs) {
            Resolved resolved = resolve(ref.getChartId(), ref.getEvidenceDigest());
            if (!resolved.ok()) {
                sb.append("<figure><div class=\"blocked\"><strong>证据不可用</strong><br>")
                  .append(esc(reasonText(resolved.status)))
                  .append("<br><small>图表 ").append(esc(ref.getChartId()))
                  .append(" · 引用版本 ").append(esc(shortDigest(ref.getEvidenceDigest())))
                  .append("</small></div></figure>");
                continue;
            }
            Map<String, Object> payload = readPayload(resolved.evidence);
            sb.append("<figure><div class=\"chart-frame\"><img alt=\"图表\" src=\"data:image/png;base64,")
              .append(Base64.getEncoder().encodeToString(resolved.evidence.getChartAsset()))
              .append("\"></div>");

            Object caption = payload.get("caption");
            sb.append("<figcaption>");
            if (caption instanceof Map) {
                @SuppressWarnings("unchecked")
                Map<String, Object> cap = (Map<String, Object>) caption;
                // **不能写死 line1..line5**：动态图注（统计对象差异 / 离散度 /
                // 跨来源不可比较）会追加 line6+。写死会把最关键的边界说明丢掉。
                List<String> keys = new ArrayList<String>(cap.keySet());
                java.util.Collections.sort(keys, new java.util.Comparator<String>() {
                    @Override public int compare(String a, String b) {
                        return Integer.compare(captionOrder(a), captionOrder(b));
                    }
                });
                for (String key : keys) {
                    Object line = cap.get(key);
                    if (line != null) {
                        sb.append("<p>").append(esc(String.valueOf(line))).append("</p>");
                    }
                }
            }
            Object source = payload.get("source");
            if (source instanceof Map) {
                @SuppressWarnings("unchecked")
                Map<String, Object> src = (Map<String, Object>) source;
                sb.append("<p>來源：").append(esc(str(src.get("datasetLabel"))))
                  .append("。").append(esc(str(src.get("versionNote"))))
                  .append("。內容版本摘要 <code>").append(esc(shortDigest(str(src.get("sha256")))))
                  .append("…</code></p>");
            }
            sb.append("</figcaption>");

            Object records = payload.get("records");
            if (records instanceof List) {
                sb.append("<table><thead><tr><th>整合編號</th><th>名稱</th><th>g/100g</th>")
                  .append("<th>n</th><th>SD</th><th>樣品狀態</th><th>定位</th></tr></thead><tbody>");
                for (Object item : (List<?>) records) {
                    if (!(item instanceof Map)) {
                        continue;
                    }
                    @SuppressWarnings("unchecked")
                    Map<String, Object> rec = (Map<String, Object>) item;
                    sb.append("<tr><td>").append(esc(str(rec.get("foodId"))))
                      .append("</td><td>").append(esc(str(rec.get("name"))))
                      .append("</td><td>").append(esc(str(rec.get("valuePer100g"))))
                      .append("</td><td>").append(esc(str(rec.get("sampleCount"))))
                      .append("</td><td>").append(esc(str(rec.get("standardDeviation"))))
                      .append("</td><td>").append(esc(str(rec.get("sampleState"))))
                      .append("</td><td>").append(esc(str(rec.get("locator"))))
                      .append("</td></tr>");
                }
                sb.append("</tbody></table>");
            }
            sb.append("<p style=\"font-size:11px;color:#8a9a95\">證據版本 ")
              .append(esc(ref.getEvidenceVersion()))
              .append("；證據摘要 <code>").append(esc(shortDigest(ref.getEvidenceDigest())))
              .append("…</code></p></figure>");
        }
        sb.append("</article></body></html>");
        return sb.toString();
    }

    // ------------------------------------------------------------ 工具

    private Map<String, Object> readPayload(ChartEvidence row) {
        try {
            @SuppressWarnings("unchecked")
            Map<String, Object> map = mapper.readValue(row.getPayloadJson(), Map.class);
            return map;
        } catch (Exception e) {
            return new LinkedHashMap<String, Object>();
        }
    }

    /** 图注键按尾部数字排：line2 必须排在 line10 前面。 */
    private static int captionOrder(String key) {
        String digits = (key == null ? "" : key).replaceAll("\\D", "");
        return digits.isEmpty() ? Integer.MAX_VALUE : Integer.parseInt(digits);
    }

    private static String reasonText(String status) {
        if (EVIDENCE_MISSING.equals(status)) {
            return "固定引用的证据包不存在（可能从未注册或已被清理），不展示裸图";
        }
        if (EVIDENCE_REVOKED.equals(status)) {
            return "该证据已被撤回，不再展示";
        }
        if (PAYLOAD_TAMPERED.equals(status)) {
            return "证据包内容与登记摘要不符，已阻断";
        }
        if (ASSET_MISMATCH.equals(status)) {
            return "图表资源与登记摘要不符，已阻断";
        }
        return "证据状态未知";
    }

    private static String nested(Map<String, Object> payload, String... path) {
        Object current = payload;
        for (String key : path) {
            if (!(current instanceof Map)) {
                return "";
            }
            @SuppressWarnings("unchecked")
            Map<String, Object> map = (Map<String, Object>) current;
            current = map.get(key);
        }
        return current == null ? "" : String.valueOf(current);
    }

    private static String str(Object value) {
        return value == null ? "" : String.valueOf(value);
    }

    private static String shortDigest(String digest) {
        return digest == null || digest.length() <= 16 ? digest : digest.substring(0, 16);
    }

    private static String now() {
        return LocalDateTime.now().format(DateTimeFormatter.ISO_LOCAL_DATE_TIME);
    }

    private static String esc(String text) {
        if (text == null) {
            return "";
        }
        return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                .replace("\"", "&quot;");
    }

    static String sha256(byte[] bytes) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] digest = md.digest(bytes);
            StringBuilder sb = new StringBuilder();
            for (byte b : digest) {
                sb.append(String.format("%02x", b));
            }
            return sb.toString();
        } catch (Exception e) {
            throw new IllegalStateException("SHA-256 不可用", e);
        }
    }
}
