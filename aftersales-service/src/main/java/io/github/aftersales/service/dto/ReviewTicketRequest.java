package io.github.aftersales.service.dto;

public record ReviewTicketRequest(
        String decision,
        String reviewer,
        String comment, Integer version) {
    public ReviewTicketRequest(String decision, String reviewer, String comment) {
        this(decision, reviewer, comment, null);
    }
}
