package io.github.aftersales.service.dto;

import java.time.OffsetDateTime;
import java.util.List;

public record OrderSummaryResponse(
        String orderId,
        String userId,
        String status,
        OffsetDateTime deliveredAt,
        long paidAmountCents,
        long refundedAmountCents,
        long reservedAmountCents,
        long availableAmountCents,
        List<String> productNames) {
}
