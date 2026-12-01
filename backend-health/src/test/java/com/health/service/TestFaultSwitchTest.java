package com.health.service;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.mock.env.MockEnvironment;

import java.nio.file.Files;
import java.nio.file.Path;

import static org.junit.jupiter.api.Assertions.*;

/**
 * 故障开关的三条边界（docs/141）。
 *
 * <p>这三条都必须可回归：故障开关会让候选保存必定失败，
 * 一旦在生产被误开，表现是"每次生成都失败，但日志看不出真实原因"。</p>
 */
class TestFaultSwitchTest {

    private MockEnvironment prodEnv() {
        MockEnvironment env = new MockEnvironment();
        env.setActiveProfiles("prod");
        return env;
    }

    private MockEnvironment devEnv() {
        MockEnvironment env = new MockEnvironment();
        env.setActiveProfiles("dev");
        return env;
    }

    @Test
    void prodWithFlagRefusesToStart(@TempDir Path dir) {
        Path flag = dir.resolve("candidate-save-fail.flag");
        TestFaultSwitch sw = new TestFaultSwitch(prodEnv(), flag::toString);
        // 生产环境只要配了开关就拒绝启动 —— 连文件存不存在都不看
        IllegalStateException e = assertThrows(IllegalStateException.class, sw::assertNotProd);
        assertTrue(e.getMessage().contains("生产环境"), e.getMessage());
    }

    @Test
    void prodWithoutFlagStartsNormally() {
        TestFaultSwitch sw = new TestFaultSwitch(prodEnv(), () -> null);
        assertDoesNotThrow(sw::assertNotProd);
        assertFalse(sw.candidateSaveShouldFail());
    }

    @Test
    void devWithFlagFileInjectsFailure(@TempDir Path dir) throws Exception {
        Path flag = dir.resolve("candidate-save-fail.flag");
        TestFaultSwitch sw = new TestFaultSwitch(devEnv(), flag::toString);
        assertDoesNotThrow(sw::assertNotProd);
        assertFalse(sw.candidateSaveShouldFail(), "文件不存在时不该注入");

        Files.write(flag, "inject".getBytes());
        assertTrue(sw.candidateSaveShouldFail(), "文件存在时应注入");
    }

    @Test
    void prodNeverInjectsEvenIfFileExists(@TempDir Path dir) throws Exception {
        Path flag = dir.resolve("candidate-save-fail.flag");
        Files.write(flag, "inject".getBytes());
        // 双重保险：即使环境变量残留、文件也在，生产也不注入
        TestFaultSwitch sw = new TestFaultSwitch(prodEnv(), flag::toString);
        assertFalse(sw.candidateSaveShouldFail());
    }
}
