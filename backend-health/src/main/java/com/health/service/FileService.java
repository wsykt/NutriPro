package com.health.service;

import com.health.dto.ApiResponse;
import com.health.entity.User;
import com.health.repository.UserRepository;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.web.multipart.MultipartFile;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;

/**
 * 文件上传服务
 * 负责头像上传、本地磁盘存储、旧头像自动清理逻辑
 * 仅使用本地磁盘，禁止任何云对象存储（OSS/MinIO）
 */
@Service
public class FileService {

    private static final Logger log = LoggerFactory.getLogger(FileService.class);

    /** 允许的图片格式 */
    private static final Set<String> ALLOWED_EXT = new HashSet<>(Arrays.asList("jpg", "jpeg", "png", "webp"));

    private final UserRepository userRepository;

    /** 本地磁盘存储路径（来自 application.yml upload.path） */
    @Value("${upload.path}")
    private String uploadPath;

    /** URL 访问前缀（来自 application.yml upload.access-prefix） */
    @Value("${upload.access-prefix}")
    private String accessPrefix;

    /** 单文件最大 MB（来自 application.yml upload.max-size-mb） */
    @Value("${upload.max-size-mb}")
    private int maxSizeMb;

    public FileService(UserRepository userRepository) {
        this.userRepository = userRepository;
    }

    /**
     * 上传用户头像
     *
     * <p>不加 {@code @Transactional}：方法内既有文件 IO（transferTo/delete）又有
     * {@code userRepository.save}，把 IO 包进数据库事务意味着 save 失败时新文件已落盘
     * 成为孤儿文件，而事务回滚并不能回收磁盘内容。单表 save 无需事务，IO 自然在事务外。</p>
     *
     * @param file   上传的图片文件
     * @param userId 用户 ID
     * @return ApiResponse.data = 头像访问 URL
     */
    public ApiResponse<String> uploadAvatar(MultipartFile file, Integer userId) {
        // -----------------------------
        // ① 文件非空校验
        // -----------------------------
        if (file == null || file.isEmpty()) {
            return ApiResponse.error(400, "上传的图片不能为空");
        }

        // -----------------------------
        // ② 文件大小校验（限制 5MB）
        // -----------------------------
        long size = file.getSize();
        if (size > (long) maxSizeMb * 1024 * 1024) {
            return ApiResponse.error(400, "图片大小不能超过 " + maxSizeMb + "MB");
        }

        // -----------------------------
        // ③ 文件格式校验（jpg/png/webp/jpeg）
        // -----------------------------
        String originalFilename = file.getOriginalFilename();
        if (originalFilename == null || !originalFilename.contains(".")) {
            return ApiResponse.error(400, "图片文件名不合法");
        }
        String ext = originalFilename.substring(originalFilename.lastIndexOf('.') + 1).toLowerCase();
        if (!ALLOWED_EXT.contains(ext)) {
            return ApiResponse.error(400, "仅支持 jpg/jpeg/png/webp 格式的图片");
        }

        // -----------------------------
        // ③-b 文件内容校验（魔数）：扩展名可随意伪造，
        //      必须读文件头签名确认真实格式，防止把非图片文件塞进上传目录
        // -----------------------------
        if (!isValidImageContent(file, ext)) {
            return ApiResponse.error(400, "图片文件内容与扩展名不符，仅支持真实的 jpg/jpeg/png/webp 图片");
        }

        // -----------------------------
        // ④ 校验用户是否存在
        // -----------------------------
        Optional<User> opt = userRepository.findById(userId);
        if (!opt.isPresent()) {
            return ApiResponse.error(404, "用户不存在");
        }
        User user = opt.get();

        // -----------------------------
        // ⑤ 解析旧头像路径，尝试删除本地旧图片（非默认头像才删）
        //    删除失败仅打印日志，不阻断上传流程
        // -----------------------------
        String oldAvatar = user.getAvatar();
        if (oldAvatar != null && !oldAvatar.trim().isEmpty()) {
            try {
                // 旧头像格式：accessPrefix/xxx.ext → 需要拼出磁盘绝对路径
                if (oldAvatar.startsWith(accessPrefix)) {
                    String fileName = oldAvatar.substring(accessPrefix.length());
                    // 去除前缀的斜杠
                    if (fileName.startsWith("/")) fileName = fileName.substring(1);
                    Path oldPath = Paths.get(uploadPath, fileName);
                    // 纵深防御：avatar 字段内容拼接出的路径必须先规范化并确认仍在上传目录内，
                    // 否则未来任何能写 avatar 的入口都会把这里变成任意文件删除。
                    // 校验不通过只跳过删除、不影响本次上传（旧头像是脏数据，删不掉也无害）。
                    Path normalized = oldPath.toAbsolutePath().normalize();
                    Path uploadRoot = Paths.get(uploadPath).toAbsolutePath().normalize();
                    if (!normalized.startsWith(uploadRoot)) {
                        log.warn("旧头像路径越出上传目录，已跳过删除: avatar={}, path={}", oldAvatar, normalized);
                    } else if (Files.exists(normalized)) {
                        Files.delete(normalized);
                        log.info("旧头像已删除: {}", normalized);
                    }
                }
            } catch (Exception e) {
                // 仅日志打印，不阻断
                log.warn("旧头像删除失败（不影响本次上传），原因：{}", e.getMessage());
            }
        }

        // -----------------------------
        // ⑥ 创建上传目录（不存在自动创建）
        // -----------------------------
        Path dirPath = Paths.get(uploadPath);
        try {
            if (!Files.exists(dirPath)) {
                Files.createDirectories(dirPath);
                log.info("自动创建上传目录: {}", dirPath.toAbsolutePath());
            }
        } catch (IOException e) {
            log.error("创建上传目录失败: {}", e.getMessage());
            return ApiResponse.error(500, "服务器内部错误：无法创建上传目录");
        }

        // -----------------------------
        // ⑦ UUID 生成新文件名，避免重名覆盖
        // -----------------------------
        String newFileName = UUID.randomUUID().toString().replace("-", "") + "." + ext;
        Path targetPath = dirPath.resolve(newFileName);

        try {
            file.transferTo(targetPath.toFile());
            log.info("头像已保存到本地磁盘: {}", targetPath.toAbsolutePath());
        } catch (IOException e) {
            log.error("文件保存失败: {}", e.getMessage());
            return ApiResponse.error(500, "服务器内部错误：头像保存失败");
        }

        // -----------------------------
        // ⑧ 拼接访问 URL 并写入 user.avatar 字段
        //    访问路径：accessPrefix + "/" + 文件名
        // -----------------------------
        String accessUrl = accessPrefix + "/" + newFileName;
        user.setAvatar(accessUrl);
        userRepository.save(user);

        // 成功返回访问路径
        return ApiResponse.success("头像上传成功", accessUrl);
    }

    /**
     * 仅用于联调测试：根据相对路径取磁盘绝对路径
     */
    public String getAbsoluteDiskPath(String fileName) {
        return Paths.get(uploadPath, fileName).toAbsolutePath().toString();
    }

    /**
     * 校验文件头魔数（签名）：扩展名可伪造，真实格式以文件头为准。
     * <ul>
     *   <li>JPEG: {@code FF D8 FF}</li>
     *   <li>PNG:  {@code 89 50 4E 47 0D 0A 1A 0A}</li>
     *   <li>WEBP: {@code RIFF????WEBP}（"WEBP" 位于偏移 8）</li>
     * </ul>
     * 读不出文件头或签名不符均返回 false（按拒绝处理，fail-closed）。
     */
    private boolean isValidImageContent(MultipartFile file, String ext) {
        byte[] header = new byte[12];
        try (InputStream in = file.getInputStream()) {
            int read = in.read(header, 0, header.length);
            if ("jpg".equals(ext) || "jpeg".equals(ext)) {
                return read >= 3
                        && (header[0] & 0xFF) == 0xFF
                        && (header[1] & 0xFF) == 0xD8
                        && (header[2] & 0xFF) == 0xFF;
            }
            if ("png".equals(ext)) {
                return read >= 8
                        && (header[0] & 0xFF) == 0x89
                        && (header[1] & 0xFF) == 0x50 // P
                        && (header[2] & 0xFF) == 0x4E // N
                        && (header[3] & 0xFF) == 0x47 // G
                        && (header[4] & 0xFF) == 0x0D
                        && (header[5] & 0xFF) == 0x0A
                        && (header[6] & 0xFF) == 0x1A
                        && (header[7] & 0xFF) == 0x0A;
            }
            if ("webp".equals(ext)) {
                return read >= 12
                        && (header[0] & 0xFF) == 0x52 // R
                        && (header[1] & 0xFF) == 0x49 // I
                        && (header[2] & 0xFF) == 0x46 // F
                        && (header[3] & 0xFF) == 0x46 // F
                        && (header[8] & 0xFF) == 0x57 // W
                        && (header[9] & 0xFF) == 0x45 // E
                        && (header[10] & 0xFF) == 0x42 // B
                        && (header[11] & 0xFF) == 0x50; // P
            }
            return false;
        } catch (IOException e) {
            log.warn("读取上传文件头失败，按校验不通过处理: {}", e.getMessage());
            return false;
        }
    }
}
