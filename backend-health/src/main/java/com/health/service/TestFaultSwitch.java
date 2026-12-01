package com.health.service;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.core.env.Environment;
import org.springframework.core.env.Profiles;
import org.springframework.stereotype.Component;

import javax.annotation.PostConstruct;
import java.io.File;
import java.util.function.Supplier;

/**
 * 隔离测试用的故障开关（**生产环境禁止启用**）。
 *
 * <p>为什么单独抽出来：故障注入代码如果散落在业务方法里，很容易在某次重构中
 * 忘了它还在，或者被误配到生产。集中到一个类里，配合 {@link #assertNotProd()} 的
 * 启动自检，至少能保证「生产带着开关起不来」。</p>
 *
 * <p>为什么用**文件开关**而不是环境变量：环境变量只能在进程启动时设定，
 * 那样"注入失败 → 解除开关 → 同进程重试"就必须重启，而重启会掩盖
 * "产物是否真的落库"这个待验证的点。文件可以运行时创建/删除。</p>
 */
@Component
public class TestFaultSwitch {

    private static final Logger log = LoggerFactory.getLogger(TestFaultSwitch.class);

    /** 候选保存故障开关的路径（指向一个文件，文件存在即注入失败） */
    static final String CANDIDATE_SAVE_FAIL_FLAG = "CANDIDATE_SAVE_FAIL_FLAG";

    private final Environment environment;
    /**
     * 开关值的来源。默认读环境变量；测试可注入，否则"生产是否拒绝启动"这条
     * 只能靠真的起一次 prod 实例来验，成本高且容易被跳过。
     */
    private final Supplier<String> flagSupplier;

    public TestFaultSwitch(Environment environment) {
        this(environment, () -> System.getenv(CANDIDATE_SAVE_FAIL_FLAG));
    }

    TestFaultSwitch(Environment environment, Supplier<String> flagSupplier) {
        this.environment = environment;
        this.flagSupplier = flagSupplier;
    }

    /**
     * 仅测试用：没有 Environment 的实例。
     *
     * <p>存在的理由：单测里构造 {@link ArticleCandidateService} 时不必起 Spring 容器。
     * 它<b>只</b>能被同包测试使用（包私有），生产注入路径始终走上面那个构造器。</p>
     */
    TestFaultSwitch() {
        this.environment = null;
        this.flagSupplier = () -> System.getenv(CANDIDATE_SAVE_FAIL_FLAG);
    }

    private boolean isProd() {
        return environment != null && environment.acceptsProfiles(Profiles.of("prod"));
    }

    /**
     * 启动自检：生产环境发现故障开关就拒绝启动。
     *
     * <p>故障开关会让候选保存必定失败。生产误开的表现是「每次生成都失败，
     * 但日志里看不出真实原因」—— 这类"静默把功能弄坏"的问题比直接崩溃难查得多，
     * 所以宁可在启动时炸掉。</p>
     */
    @PostConstruct
    void assertNotProd() {
        String flag = flagSupplier.get();
        boolean configured = flag != null && !flag.trim().isEmpty();
        if (!configured) return;
        if (isProd()) {
            throw new IllegalStateException(
                    "生产环境（profile=prod）不允许配置 " + CANDIDATE_SAVE_FAIL_FLAG
                            + "：该开关会让候选保存必定失败。请清除后重启。");
        }
        log.warn("⚠️ 隔离测试故障开关已配置：{} = {}（仅限测试环境）", CANDIDATE_SAVE_FAIL_FLAG, flag);
    }

    /**
     * 候选保存是否应当失败。
     *
     * <p>生产环境即使环境变量残留也不会生效 —— 双重保险（启动自检 + 运行时再判一次）。</p>
     */
    public boolean candidateSaveShouldFail() {
        String flag = flagSupplier.get();
        if (flag == null || flag.trim().isEmpty()) return false;
        if (isProd()) return false;
        return new File(flag.trim()).exists();
    }

    /** 开关文件路径，仅用于把路径写进**日志**（绝不写进对外响应）。 */
    String flagPathForLog() {
        String flag = flagSupplier.get();
        return flag == null ? "" : flag.trim();
    }
}
