package io.github.aftersales.service.controller;

import io.github.aftersales.service.dto.OrderDetailResponse;
import io.github.aftersales.service.dto.OrderSummaryResponse;
import io.github.aftersales.service.dto.RefundHistoryResponse;
import io.github.aftersales.service.service.OrderQueryService;
import io.github.aftersales.service.service.RefundDiagnosisService;
import java.util.List;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

@RestController
@RequestMapping("/api/orders")
public class OrderController {

    private final OrderQueryService orderQueryService;

    private final RefundDiagnosisService diagnosis;

    public OrderController(OrderQueryService orderQueryService, RefundDiagnosisService diagnosis) {
        this.orderQueryService = orderQueryService;
        this.diagnosis = diagnosis;
    }

    @io.github.aftersales.service.service.RateLimit
    @GetMapping("/{orderId}/refund-diagnosis")
    public RefundDiagnosisService.Snapshot diagnose(@PathVariable("orderId") String orderId,
                                                     @RequestParam("userId") String userId) {
        return diagnosis.get(userId, orderId);
    }

    @io.github.aftersales.service.service.RateLimit
    @GetMapping
    public List<OrderSummaryResponse> listUserOrders(@RequestParam("userId") String userId) {
        return orderQueryService.listUserOrders(userId);
    }

    @io.github.aftersales.service.service.RateLimit
    @GetMapping("/{orderId}")
    public OrderDetailResponse getOrderDetail(
            @PathVariable("orderId") String orderId,
            @RequestParam("userId") String userId) {
        return orderQueryService.getOrderDetail(orderId, userId);
    }

    @io.github.aftersales.service.service.RateLimit
    @GetMapping("/{orderId}/refund-history")
    public RefundHistoryResponse getRefundHistory(
            @PathVariable("orderId") String orderId,
            @RequestParam("userId") String userId) {
        return orderQueryService.getRefundHistory(orderId, userId);
    }
}
