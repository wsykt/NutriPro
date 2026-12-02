package com.health.config;

import com.health.entity.User;
import com.health.repository.UserRepository;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.boot.CommandLineRunner;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.core.env.Environment;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.stereotype.Component;

import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.List;

/**
 * 生产启动自检（fail-fast）。
 *
 * <p>背景（docs/210）：此前生产环境遇到相对数据库路径、公开演示口令、相对上传目录时，
 * 只打印一行 ERROR 就继续启动。后果是"看起来起来了"：可能在错误的工作目录静默新建
 * 一个空库、admin 仍能被任何人用 admin123 登录、上传文件写到进程 CWD 下。</p>
 *
 * <p>本类只做启动前判定，不改任何业务数据与业务语义：
 * <ul>
 *   <li>HEALTH_DB_PATH / spring.datasource.url 必须是绝对路径（且不是内存库）；</li>
 *   <li>ENV_MODE 必须显式为 prod（避免 AI 侧按开发档跑）；</li>
 *   <li>admin 不得仍匹配 README 公开的演示口令；</li>
 *   <li>upload.path 必须是绝对路径。</li>
 * </ul>
 * 任一项不满足即抛异常终止启动；开发环境（非 prod）完全不进入本逻辑。</p>
 *
 * <p>执行顺序放在 {@link Ordered#HIGHEST_PRECEDENCE}：必须早于
 * {@code DataInitializer}，否则它可能已经建了 admin 或播种了数据。</p>
 */
@Component
@Order(Ordered.HIGHEST_PRECEDENCE)
public class ProductionStartupGuard implements CommandLineRunner {

    private static final Logger log = LoggerFactory.getLogger(ProductionStartupGuard.class);

    /** README 中公开的演示管理员口令，仅用于只读比对。 */
    static final String DEMO_ADMIN_PASSWORD = "admin123";

    private final Environment env;
    private final UserRepository userRepository;
    private final PasswordEncoder passwordEncoder;

    public ProductionStartupGuard(Environment env, UserRepository userRepository,
                                  PasswordEncoder passwordEncoder) {
        this.env = env;
        this.userRepository = userRepository;
        this.passwordEncoder = passwordEncoder;
    }

    @Override
    public void run(String... args) {
        if (!isProd()) {
            return;
        }
        List<String> problems = collectViolations(
                env.getProperty("spring.datasource.url"),
                env.getProperty("upload.path"),
                resolveEnvMode(),
                adminUsesDemoPassword());

        if (!problems.isEmpty()) {
            StringBuilder sb = new StringBuilder();
            sb.append("生产启动自检未通过（共 ").append(problems.size()).append(" 项）：");
            for (int i = 0; i < problems.size(); i++) {
                sb.append("\n  ").append(i + 1).append(". ").append(problems.get(i));
            }
            sb.append("\n修复后重启；开发环境（非 prod）不受此检查影响。");
            throw new IllegalStateException(sb.toString());
        }
        log.info("生产启动自检通过：数据库路径、ENV_MODE、admin 口令、上传目录均符合要求");
    }

    /**
     * 纯判定逻辑（包内可见，便于单测）。
     *
     * @param datasourceUrl          spring.datasource.url
     * @param uploadPath             upload.path
     * @param envMode                ENV_MODE / app.env
     * @param adminUsesDemoPassword  true=仍匹配演示口令；false=已改；null=无法校验（表缺失等）
     * @return 违规项，空列表表示通过
     */
    static List<String> collectViolations(String datasourceUrl, String uploadPath,
                                          String envMode, Boolean adminUsesDemoPassword) {
        List<String> problems = new ArrayList<>();

        String dbPath = sqlitePath(datasourceUrl);
        if (dbPath == null || dbPath.trim().isEmpty()) {
            problems.add("无法从 spring.datasource.url 解析数据库路径（当前="
                    + datasourceUrl + "）；生产请设置 HEALTH_DB_PATH=/绝对路径/health.db");
        } else if (":memory:".equals(dbPath.trim())) {
            problems.add("生产不允许使用内存数据库（HEALTH_DB_PATH=:memory:），重启即丢数据");
        } else if (!isAbsolutePath(dbPath)) {
            problems.add("数据库路径不是绝对路径（当前=" + dbPath
                    + "）；换工作目录会静默新建空库，生产请设置 HEALTH_DB_PATH=/绝对路径/health.db");
        }

        if (envMode == null || !"prod".equalsIgnoreCase(envMode.trim())) {
            problems.add("ENV_MODE 不是 prod（当前="
                    + (envMode == null || envMode.trim().isEmpty() ? "<未设置>" : envMode)
                    + "）；请显式设置 ENV_MODE=prod，否则 AI 侧会按开发档关闭生产开关");
        }

        if (Boolean.TRUE.equals(adminUsesDemoPassword)) {
            problems.add("admin 账号仍在使用公开演示口令 admin123；请先改为强口令再以 prod 启动");
        } else if (adminUsesDemoPassword == null) {
            problems.add("无法校验 admin 口令（user 表不可用或尚未迁移）；请先执行 docs/210 的迁移清单");
        }

        if (uploadPath == null || uploadPath.trim().isEmpty()) {
            problems.add("upload.path 未设置；生产请设置 UPLOAD_PATH=/绝对路径/uploads");
        } else if (!isAbsolutePath(uploadPath)) {
            problems.add("upload.path 不是绝对路径（当前=" + uploadPath
                    + "）；会写到进程 CWD，生产请设置 UPLOAD_PATH=/绝对路径/uploads");
        }

        return problems;
    }

    /**
     * 从 jdbc:sqlite:xxx 中取出文件路径；非 SQLite URL 返回 null。
     *
     * <p>URL 可能带连接参数（如 {@code ?journal_mode=WAL&busy_timeout=5000}，见
     * application.yml），参数不属于文件路径，必须剥掉再判定绝对路径与内存库。</p>
     */
    static String sqlitePath(String datasourceUrl) {
        if (datasourceUrl == null) {
            return null;
        }
        String prefix = "jdbc:sqlite:";
        if (!datasourceUrl.startsWith(prefix)) {
            return null;
        }
        String path = datasourceUrl.substring(prefix.length());
        int query = path.indexOf('?');
        return query >= 0 ? path.substring(0, query) : path;
    }

    private static boolean isAbsolutePath(String raw) {
        try {
            Path path = Paths.get(raw);
            return path.isAbsolute();
        } catch (Exception e) {
            return false;
        }
    }

    /**
     * 只读比对 admin 是否仍匹配演示口令。
     * 表不存在/查询失败返回 null，由调用方作为"无法校验"处理，而不是放行。
     */
    private Boolean adminUsesDemoPassword() {
        try {
            User admin = userRepository.findByUsername("admin").orElse(null);
            if (admin == null || admin.getPassword() == null || admin.getPassword().isEmpty()) {
                return Boolean.FALSE;
            }
            return passwordEncoder.matches(DEMO_ADMIN_PASSWORD, admin.getPassword());
        } catch (Exception e) {
            log.error("生产启动自检读取 admin 失败：{}", e.getMessage());
            return null;
        }
    }

    private String resolveEnvMode() {
        String value = env.getProperty("app.env");
        if (value == null || value.trim().isEmpty()) {
            value = env.getProperty("ENV_MODE");
        }
        return value;
    }

    private boolean isProd() {
        for (String profile : env.getActiveProfiles()) {
            if ("prod".equalsIgnoreCase(profile)) {
                return true;
            }
        }
        // 与 DataInitializer 保持一致：ENV_MODE=prod 也视为生产，避免只设置一半
        String mode = resolveEnvMode();
        return mode != null && "prod".equalsIgnoreCase(mode.trim());
    }
}
