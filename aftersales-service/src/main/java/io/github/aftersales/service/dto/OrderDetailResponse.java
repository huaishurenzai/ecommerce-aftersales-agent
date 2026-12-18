package io.github.aftersales.service.dto;

import java.time.OffsetDateTime;
import java.util.List;

public record OrderDetailResponse(
        String orderId,
        String userId,
        String status,
        OffsetDateTime deliveredAt,
        long paidAmountCents,
        long refundedAmountCents,
        long reservedAmountCents,
        long availableAmountCents,
        List<OrderItemResponse> items) {

    public record OrderItemResponse(
            String orderItemId,
            String skuId,
            String productName,
            long unitPriceCents,
            int quantity,
            int refundedQuantity,
            int reservedQuantity,
            int availableQuantity,
            long paidAmountCents,
            long refundedAmountCents,
            long reservedAmountCents,
            long availableAmountCents) {
    }
}
