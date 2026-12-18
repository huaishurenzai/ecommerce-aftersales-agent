package io.github.aftersales.service.controller;

import io.github.aftersales.service.dto.OrderDetailResponse;
import io.github.aftersales.service.dto.OrderSummaryResponse;
import io.github.aftersales.service.dto.RefundHistoryResponse;
import io.github.aftersales.service.service.OrderQueryService;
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

    public OrderController(OrderQueryService orderQueryService) {
        this.orderQueryService = orderQueryService;
    }

    @GetMapping
    public List<OrderSummaryResponse> listUserOrders(@RequestParam("userId") String userId) {
        return orderQueryService.listUserOrders(userId);
    }

    @GetMapping("/{orderId}")
    public OrderDetailResponse getOrderDetail(
            @PathVariable("orderId") String orderId,
            @RequestParam("userId") String userId) {
        return orderQueryService.getOrderDetail(orderId, userId);
    }

    @GetMapping("/{orderId}/refund-history")
    public RefundHistoryResponse getRefundHistory(
            @PathVariable("orderId") String orderId,
            @RequestParam("userId") String userId) {
        return orderQueryService.getRefundHistory(orderId, userId);
    }
}
