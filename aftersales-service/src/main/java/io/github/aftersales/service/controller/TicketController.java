package io.github.aftersales.service.controller;

import io.github.aftersales.service.dto.CreateTicketRequest;
import io.github.aftersales.service.dto.ReviewTicketRequest;
import io.github.aftersales.service.dto.TicketResponse;
import io.github.aftersales.service.service.TicketService;
import io.github.aftersales.service.service.RefundApproval;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestParam;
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

    private final RefundApproval approvals;

    public TicketController(TicketService ticketService, RefundApproval approvals) {
        this.approvals = approvals;
        this.ticketService = ticketService;
    }

    @io.github.aftersales.service.service.RateLimit(dimension="orderId", max=15)
    @PostMapping("/authorizations")
    public ResponseEntity<RefundApproval.Grant> authorize(
            @RequestHeader(value="Authorization", required=false) String auth,
            @RequestBody RefundApproval.Consent consent) {
        return ResponseEntity.ok().cacheControl(org.springframework.http.CacheControl.noStore())
                .body(approvals.authorize(auth, consent));
    }

    @GetMapping("/quote")
    @io.github.aftersales.service.service.RateLimit
    public TicketService.Quote quote(@RequestParam String userId, @RequestParam String orderId,
            @RequestParam String orderItemId, @RequestParam int quantity, @RequestParam String reasonCode) {
        return ticketService.quote(userId,orderId,orderItemId,quantity,reasonCode);
    }

    public record Cancel(String reason) {}

    @PostMapping("/{ticketId}/cancel-failed")
    public TicketResponse cancel(@PathVariable String ticketId,
            @RequestHeader(value="Authorization", required=false) String auth, @RequestBody Cancel cancel) {
        return ticketService.cancelFailed(ticketId, approvals.operator(auth), cancel.reason());
    }

    @io.github.aftersales.service.service.RateLimit
    @PostMapping
    public ResponseEntity<TicketResponse> createTicket(@RequestBody CreateTicketRequest request,
            @RequestHeader(value="X-Refund-Approval", required=false) String approval) {
        TicketResponse response = ticketService.createTicket(request, approval);
        HttpStatus status = response.idempotentReplay() ? HttpStatus.OK : HttpStatus.CREATED;
        return ResponseEntity.status(status).body(response);
    }

    @io.github.aftersales.service.service.RateLimit
    @GetMapping("/by-request/{requestId}")
    public TicketResponse getTicketByRequestId(@PathVariable("requestId") String requestId) {
        return ticketService.getTicketByRequestId(requestId);
    }

    @io.github.aftersales.service.service.RateLimit
    @GetMapping("/{ticketId}")
    public TicketResponse getTicketById(@PathVariable("ticketId") String ticketId) {
        return ticketService.getTicketById(ticketId);
    }

    @PostMapping("/{ticketId}/review")
    public TicketResponse reviewTicket(
            @PathVariable("ticketId") String ticketId,
            @RequestHeader(value="Authorization", required=false) String auth,
            @RequestBody ReviewTicketRequest request) {
        approvals.requireStaff(auth);
        return ticketService.reviewTicket(ticketId, request);
    }

    @PostMapping("/{ticketId}/simulate-refund")
    public TicketResponse simulateRefund(@PathVariable("ticketId") String ticketId,
            @RequestHeader(value="Authorization", required=false) String auth) {
        approvals.requireStaff(auth);
        return ticketService.simulateRefund(ticketId);
    }
}
