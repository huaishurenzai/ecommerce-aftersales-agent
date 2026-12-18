package io.github.aftersales.service.service;

import io.github.aftersales.service.config.PartialRefundRuleProperties;
import io.github.aftersales.service.dto.PartialRefundRuleResponse;
import java.util.List;
import org.springframework.stereotype.Service;

@Service
public class RuleQueryService {

    private final PartialRefundRuleProperties properties;

    public RuleQueryService(PartialRefundRuleProperties properties) {
        this.properties = properties;
    }

    public PartialRefundRuleResponse getPartialRefundRule() {
        return new PartialRefundRuleResponse(
                properties.getAftersalesWindowDays(),
                properties.getAutoApproveMaxAmountCents(),
                properties.getAutoApproveMaxDaysSinceDelivered(),
                List.copyOf(properties.getManualReviewReasonCodes()),
                List.copyOf(properties.getEligibleOrderStatuses()));
    }
}
