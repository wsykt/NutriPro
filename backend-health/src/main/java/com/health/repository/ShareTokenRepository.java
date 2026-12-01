package com.health.repository;

import com.health.entity.ShareToken;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;
import java.util.Optional;

public interface ShareTokenRepository extends JpaRepository<ShareToken, Integer> {

    Optional<ShareToken> findByTokenHash(String tokenHash);

    List<ShareToken> findByOwnerUserIdOrderByCreatedAtDesc(Integer ownerUserId);

    List<ShareToken> findBySubjectUserId(Integer subjectUserId);

    /**
     * 删号时清理分享令牌：owner 与 subject 两个方向都要删。
     * subject 方向尤其关键 —— 监护人代分享的被监护人被删号后，
     * 令牌若残留，陌生人仍可凭令牌查看"已删除用户"的健康数据（隐私合规风险）。
     */
    void deleteByOwnerUserId(Integer ownerUserId);

    void deleteBySubjectUserId(Integer subjectUserId);
}
