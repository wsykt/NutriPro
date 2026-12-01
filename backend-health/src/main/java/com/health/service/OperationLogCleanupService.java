package com.health.service;

import com.health.repository.OperationLogRepository;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 操作记录清理（T2 遗留）。
 *
 * 为什么需要：{@code operation_log} 每笔写操作都会加一行，没有任何上限。
 * 开发库跑几周就能看出增长，生产环境会更快 —— 而这张表只是审计用途，
 * 过期记录几乎不会被查。
 *
 * 保留期为什么可配置：合规要求各行业不同，硬编码一个数字要么不合规、要么浪费空间。
 */
@Service
public class OperationLogCleanupService {

    private static final Logger log = LoggerFactory.getLogger(OperationLogCleanupService.class);

    private final OperationLogRepository repository;

    /** 保留天数，默认 90 天。0 或负数表示不清理（谨慎使用）。 */
    @Value("${operation-log.retention-days:90}")
    private int retentionDays;

    public OperationLogCleanupService(OperationLogRepository repository) {
        this.repository = repository;
    }

    /**
     * 每天凌晨 3:17 清理一次。
     *
     * 时间选在凌晨：批量删除会锁表，避开业务高峰。
     * 用 cron 而不是 fixedRate：清理不需要"启动后 N 秒跑一次"，
     * 固定时刻更可预测（也便于运维排查）。
     */
    @Scheduled(cron = "${operation-log.cleanup-cron:0 17 3 * * ?}")
    @Transactional
    public void cleanup() {
        if (retentionDays <= 0) {
            log.info("操作记录清理已禁用（retention-days={}）", retentionDays);
            return;
        }
        long before = System.currentTimeMillis() - retentionDays * 24L * 60 * 60 * 1000;
        try {
            int deleted = repository.deleteByCreatedAtBefore(before);
            if (deleted > 0) {
                log.info("清理操作记录 {} 条（保留 {} 天）", deleted, retentionDays);
            }
        } catch (Exception e) {
            // 清理失败不该影响服务 —— 记录并等下一次
            log.warn("操作记录清理失败: {}", e.getMessage());
        }
    }
}
