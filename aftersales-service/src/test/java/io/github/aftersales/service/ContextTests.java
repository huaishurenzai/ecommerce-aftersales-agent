package io.github.aftersales.service;

import io.github.aftersales.service.config.QueryPool;
import io.github.aftersales.service.controller.ContextController;
import io.github.aftersales.service.service.*;
import io.github.aftersales.service.dto.*;
import static org.mockito.Mockito.*;
import static org.assertj.core.api.Assertions.assertThat;
import org.junit.jupiter.api.Test;

class ContextTests {
    @Test void slowShippingDoesNotDelayRefundData() throws Exception {
        var orders = mock(OrderQueryService.class);
        var rules = mock(RuleQueryService.class);
        var detail = mock(OrderDetailResponse.class);
        var history = mock(RefundHistoryResponse.class);
        var rule = mock(PartialRefundRuleResponse.class);
        when(orders.getOrderDetail("o","u")).thenReturn(detail);
        when(orders.getRefundHistory("o","u")).thenReturn(history);
        when(rules.getPartialRefundRule()).thenReturn(rule);
        when(orders.basic("o","u")).thenAnswer(call -> { Thread.sleep(2000); return null; });
        var pool = new QueryPool().contextPool();
        try {
            long start = System.nanoTime();
            var result = new ContextController(orders,rules,pool).context("o","u");
            assertThat((System.nanoTime()-start)/1000000).isLessThan(600);
            assertThat(result.logisticsDegraded()).isTrue();
            assertThat(result.history()).isSameAs(history);
            assertThat(result.order()).isSameAs(detail);
            assertThat(result.rules()).isSameAs(rule);
        } finally { pool.shutdownNow(); }
    }
}
