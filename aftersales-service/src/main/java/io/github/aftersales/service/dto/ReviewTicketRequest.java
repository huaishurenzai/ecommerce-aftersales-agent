package io.github.aftersales.service.dto;

public record ReviewTicketRequest(
        String decision,
        String reviewer,
        String comment) {
}
