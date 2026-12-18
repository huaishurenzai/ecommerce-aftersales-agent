package io.github.aftersales.service.domain.enums;

import java.util.Locale;

public enum ReviewDecision {
    APPROVE(TicketAction.REVIEW_APPROVE),
    REJECT(TicketAction.REVIEW_REJECT);

    private final TicketAction action;

    ReviewDecision(TicketAction action) {
        this.action = action;
    }

    public TicketAction toAction() {
        return action;
    }

    public static ReviewDecision parse(String raw) {
        if (raw == null || raw.isBlank()) {
            throw new IllegalArgumentException("decision must not be blank");
        }
        return ReviewDecision.valueOf(raw.trim().toUpperCase(Locale.ROOT));
    }
}
