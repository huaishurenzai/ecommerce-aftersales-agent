package io.github.aftersales.service.service;

import io.github.aftersales.service.config.PartialRefundRuleProperties;
import io.github.aftersales.service.dto.PartialRefundRuleResponse;
import java.util.List;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.stereotype.Service;

@Service
public class RuleQueryService {

    private final RefundTraffic cache;
    private final JdbcTemplate db;
    private final PartialRefundRuleProperties properties;
    private final String key;

    public RuleQueryService(PartialRefundRuleProperties properties, RefundTraffic cache, JdbcTemplate db) {
        this.properties = properties;
        this.cache = cache;
        this.db = db;
        this.key = "refund:rules:" + configured().hashCode();
    }

    public PartialRefundRuleResponse getPartialRefundRule() {
        return cache.cached(key, PartialRefundRuleResponse.class, this::current);
    }

    PartialRefundRuleResponse current() {
        var defaults = configured();
        return db.query("SELECT window_days,auto_cents,auto_days FROM refund_rule WHERE id=1",
                rs -> {
                    if (!rs.next()) return defaults;
                    return new PartialRefundRuleResponse(rs.getInt(1),rs.getLong(2),rs.getInt(3),
                            defaults.manualReviewReasonCodes(),defaults.eligibleOrderStatuses());
                });
    }

    @Transactional
    public void updateThresholds(int window, long cents, int days) {
        if (window < 0 || cents < 0 || days < 0 || days > window)
            throw new IllegalArgumentException("Invalid refund thresholds");
        db.update("""
                INSERT INTO refund_rule(id,window_days,auto_cents,auto_days) VALUES(1,?,?,?)
                ON DUPLICATE KEY UPDATE window_days=?,auto_cents=?,auto_days=?
                """, window,cents,days,window,cents,days);
        cache.deleteAfterCommit(key);
    }

    private PartialRefundRuleResponse configured() {
        return new PartialRefundRuleResponse(
                properties.getAftersalesWindowDays(),
                properties.getAutoApproveMaxAmountCents(),
                properties.getAutoApproveMaxDaysSinceDelivered(),
                List.copyOf(properties.getManualReviewReasonCodes()),
                List.copyOf(properties.getEligibleOrderStatuses()));
    }
}
