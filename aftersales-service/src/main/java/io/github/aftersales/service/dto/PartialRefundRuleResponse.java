package io.github.aftersales.service.dto;

import java.util.List;

public record PartialRefundRuleResponse(
        int aftersalesWindowDays,
        long autoApproveMaxAmountCents,
        int autoApproveMaxDaysSinceDelivered,
        List<String> manualReviewReasonCodes,
        List<String> eligibleOrderStatuses) {
}
