package io.github.aftersales.service.dto;

import java.time.OffsetDateTime;

public record TicketResponse(
        String ticketId,
        String requestId,
        String orderId,
        String orderItemId,
        int quantity,
        long refundAmountCents,
        String reasonCode,
        String reasonDetail,
        String status,
        boolean reviewRequired,
        String reviewReason,
        String reviewer,
        String reviewComment,
        OffsetDateTime reviewedAt,
        OffsetDateTime refundedAt,
        boolean idempotentReplay,
        OrderQuotaSnapshot orderQuotaSnapshot,
        String traceId,
        OffsetDateTime createdAt, int version) {

    public record OrderQuotaSnapshot(
            long paidAmountCents,
            long refundedAmountCents,
            long reservedAmountCents,
            long availableAmountCents) {
    }
}
