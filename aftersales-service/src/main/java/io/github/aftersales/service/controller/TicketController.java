package io.github.aftersales.service.controller;

import io.github.aftersales.service.dto.CreateTicketRequest;
import io.github.aftersales.service.dto.ReviewTicketRequest;
import io.github.aftersales.service.dto.TicketResponse;
import io.github.aftersales.service.service.TicketService;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@RequestMapping("/api/tickets")
public class TicketController {

    private final TicketService ticketService;

    public TicketController(TicketService ticketService) {
        this.ticketService = ticketService;
    }

    @PostMapping
    public ResponseEntity<TicketResponse> createTicket(@RequestBody CreateTicketRequest request) {
        TicketResponse response = ticketService.createTicket(request);
        HttpStatus status = response.idempotentReplay() ? HttpStatus.OK : HttpStatus.CREATED;
        return ResponseEntity.status(status).body(response);
    }

    @GetMapping("/by-request/{requestId}")
    public TicketResponse getTicketByRequestId(@PathVariable("requestId") String requestId) {
        return ticketService.getTicketByRequestId(requestId);
    }

    @GetMapping("/{ticketId}")
    public TicketResponse getTicketById(@PathVariable("ticketId") String ticketId) {
        return ticketService.getTicketById(ticketId);
    }

    @PostMapping("/{ticketId}/review")
    public TicketResponse reviewTicket(
            @PathVariable("ticketId") String ticketId,
            @RequestBody ReviewTicketRequest request) {
        return ticketService.reviewTicket(ticketId, request);
    }

    @PostMapping("/{ticketId}/simulate-refund")
    public TicketResponse simulateRefund(@PathVariable("ticketId") String ticketId) {
        return ticketService.simulateRefund(ticketId);
    }
}
