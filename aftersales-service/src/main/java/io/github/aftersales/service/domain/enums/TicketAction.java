package io.github.aftersales.service.domain.enums;

public enum TicketAction {
    REVIEW_APPROVE(TicketStatus.APPROVED),
    REVIEW_REJECT(TicketStatus.REJECTED),
    SIMULATE_REFUND(TicketStatus.REFUNDED);

    private final TicketStatus targetStatus;

    TicketAction(TicketStatus targetStatus) {
        this.targetStatus = targetStatus;
    }

    public TicketStatus targetStatus() {
        return targetStatus;
    }
}
