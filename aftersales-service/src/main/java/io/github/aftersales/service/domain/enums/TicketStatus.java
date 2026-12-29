package io.github.aftersales.service.domain.enums;

import java.util.Collections;
import java.util.EnumMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;

public enum TicketStatus {
    PENDING_REVIEW(false),
    APPROVED(false),
    REJECTED(true),
    CANCELLED(true),
    REFUNDED(true);

    private static final class Transitions {
        private static final Map<TicketStatus, Map<TicketAction, TicketStatus>> TRANSITIONS;

        static {
            Map<TicketStatus, Map<TicketAction, TicketStatus>> table = new EnumMap<>(TicketStatus.class);

            Map<TicketAction, TicketStatus> pendingTransitions = new EnumMap<>(TicketAction.class);
            pendingTransitions.put(TicketAction.REVIEW_APPROVE, APPROVED);
            pendingTransitions.put(TicketAction.REVIEW_REJECT, REJECTED);
            table.put(PENDING_REVIEW, Collections.unmodifiableMap(pendingTransitions));

            Map<TicketAction, TicketStatus> approvedTransitions = new EnumMap<>(TicketAction.class);
            approvedTransitions.put(TicketAction.SIMULATE_REFUND, REFUNDED);
            table.put(APPROVED, Collections.unmodifiableMap(approvedTransitions));

            table.put(REJECTED, Collections.emptyMap());
            table.put(REFUNDED, Collections.emptyMap());

            TRANSITIONS = Collections.unmodifiableMap(table);
        }
    }

    private final boolean terminal;

    TicketStatus(boolean terminal) {
        this.terminal = terminal;
    }

    public boolean isTerminal() {
        return terminal;
    }

    public List<TicketAction> allowedActions() {
        return List.copyOf(Transitions.TRANSITIONS.getOrDefault(this, Collections.emptyMap()).keySet());
    }

    public List<String> allowedActionNames() {
        return allowedActions().stream().map(Enum::name).toList();
    }

    public Optional<TicketStatus> nextStatus(TicketAction action) {
        if (action == null) {
            return Optional.empty();
        }
        return Optional.ofNullable(Transitions.TRANSITIONS.getOrDefault(this, Collections.emptyMap()).get(action));
    }

    public boolean canApply(TicketAction action) {
        return nextStatus(action).isPresent();
    }

    public static TicketStatus fromValue(String raw) {
        if (raw == null || raw.isBlank()) {
            throw new IllegalStateException("Ticket status must not be blank");
        }
        return TicketStatus.valueOf(raw.trim().toUpperCase(Locale.ROOT));
    }
}
