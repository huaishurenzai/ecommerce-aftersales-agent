package io.github.aftersales.service.dto;

public record CreateTicketRequest(
        String requestId,
        String userId,
        String orderId,
        String orderItemId,
        Integer quantity,
        String reasonCode,
        String reasonDetail) {
}
