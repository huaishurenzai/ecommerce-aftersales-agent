package io.github.aftersales.service.dto;

public record CreateTicketRequest(
        String requestId,
        String userId,
        String orderId,
        String orderItemId,
        Integer quantity,
        String reasonCode,
        String reasonDetail, String sessionId, String checkpointId, Long amountCents) {
    public CreateTicketRequest(String requestId, String userId, String orderId, String item,
                               Integer qty, String reason, String detail) {
        this(requestId, userId, orderId, item, qty, reason, detail, null, null, null);
    }
}
