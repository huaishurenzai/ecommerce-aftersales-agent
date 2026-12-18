package io.github.aftersales.service.dto;

import java.time.OffsetDateTime;
import java.util.List;

public record RefundHistoryResponse(
        String orderId,
        List<RefundHistoryTicketItem> tickets) {

    public record RefundHistoryTicketItem(
            String ticketId,
            String requestId,
            String orderItemId,
            String productName,
            int quantity,
            long refundAmountCents,
            String reasonCode,
            String reasonDetail,
            String status,
            OffsetDateTime createdAt) {
    }
}
