package io.github.aftersales.service.controller;

import io.github.aftersales.service.common.ApiException;
import io.github.aftersales.service.dto.*;
import io.github.aftersales.service.service.*;
import java.util.concurrent.*;
import java.time.*;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.*;

@RestController
public class ContextController {
    private final OrderQueryService orders;
    private final RuleQueryService rules;
    private final ThreadPoolExecutor pool;

    public ContextController(OrderQueryService orders, RuleQueryService rules, ThreadPoolExecutor pool) {
        this.orders = orders;
        this.rules = rules;
        this.pool = pool;
    }

    public record Context(OrderDetailResponse order, RefundHistoryResponse history,
                          PartialRefundRuleResponse rules, OrderQueryService.Basic logistics,
                          boolean logisticsDegraded, boolean withinWindow) {}

    @GetMapping("/api/orders/{orderId}/context")
    @RateLimit
    public Context context(@PathVariable String orderId, @RequestParam String userId) {
        try {
            var detail = CompletableFuture.supplyAsync(() -> orders.getOrderDetail(orderId,userId), pool);
            var history = CompletableFuture.supplyAsync(() -> orders.getRefundHistory(orderId,userId), pool);
            var policy = CompletableFuture.supplyAsync(rules::getPartialRefundRule, pool);
            OrderQueryService.Basic shipping;
            try {
                shipping = CompletableFuture.supplyAsync(() -> orders.basic(orderId,userId), pool)
                        .completeOnTimeout(null, 100, TimeUnit.MILLISECONDS).exceptionally(e -> null).join();
            } catch (RejectedExecutionException e) {
                shipping = null;
            }
            var order = detail.join();
            var rule = policy.join();
            boolean within = order.deliveredAt()!=null && !LocalDate.now(ZoneId.of("Asia/Shanghai"))
                    .isAfter(order.deliveredAt().toLocalDate().plusDays(rule.aftersalesWindowDays()));
            return new Context(order,history.join(),rule,shipping,shipping==null,within);
        } catch (CompletionException ex) {
            if (ex.getCause() instanceof ApiException api) throw api;
            throw ex;
        } catch (RejectedExecutionException ex) {
            throw new ApiException(HttpStatus.SERVICE_UNAVAILABLE,"CONTEXT_BUSY","查询繁忙，请稍后重试");
        }
    }
}
