package io.github.aftersales.service;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import io.github.aftersales.service.common.GlobalExceptionHandler;
import io.github.aftersales.service.common.TraceIdFilter;
import io.github.aftersales.service.config.PartialRefundRuleProperties;
import io.github.aftersales.service.controller.OrderController;
import io.github.aftersales.service.controller.RuleController;
import io.github.aftersales.service.domain.entity.AftersalesTicketEntity;
import io.github.aftersales.service.domain.entity.OrderEntity;
import io.github.aftersales.service.domain.entity.OrderItemEntity;
import io.github.aftersales.service.mapper.AftersalesTicketMapper;
import io.github.aftersales.service.mapper.OrderItemMapper;
import io.github.aftersales.service.mapper.OrderMapper;
import io.github.aftersales.service.service.OrderQueryService;
import io.github.aftersales.service.service.RefundDiagnosisService;
import io.github.aftersales.service.service.RuleQueryService;
import java.time.LocalDateTime;
import java.util.List;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

@ExtendWith(MockitoExtension.class)
class OrderAndRuleApiTests {

    @Mock
    private OrderMapper orderMapper;

    @Mock
    private OrderItemMapper orderItemMapper;

    @Mock
    private AftersalesTicketMapper ticketMapper;

    private MockMvc mockMvc;

    @Mock
    private RefundDiagnosisService diagnosis;

    @BeforeEach
    void setUp() {
        OrderQueryService orderQueryService = new OrderQueryService(orderMapper, orderItemMapper, ticketMapper, new io.github.aftersales.service.service.RefundTraffic(false, null, 30));
        var db = new org.springframework.jdbc.core.JdbcTemplate(
                new org.springframework.jdbc.datasource.DriverManagerDataSource(
                        "jdbc:h2:mem:thresholds;MODE=MySQL;DB_CLOSE_DELAY=-1","sa",""));
        db.execute("CREATE TABLE IF NOT EXISTS refund_rule(id INT PRIMARY KEY,window_days INT,auto_cents BIGINT,auto_days INT)");
        RuleQueryService ruleQueryService = new RuleQueryService(new PartialRefundRuleProperties(),
                new io.github.aftersales.service.service.RefundTraffic(false,null,30),db);
        mockMvc = MockMvcBuilders
                .standaloneSetup(new OrderController(orderQueryService, diagnosis), new RuleController(ruleQueryService))
                .setControllerAdvice(new GlobalExceptionHandler())
                .addFilters(new TraceIdFilter())
                .build();
    }

    @Test
    void shouldListUserOrdersWithProductSummary() throws Exception {
        OrderEntity order = buildOrder("ORD-20261201-001", "U-1001", 21500, 0, 0);
        OrderItemEntity item1 = buildItem("ITEM-001-A", "ORD-20261201-001", "SKU-CUP-01", "保温杯（白色 500ml）", 6000, 2, 0, 0);
        OrderItemEntity item2 = buildItem("ITEM-001-B", "ORD-20261201-001", "SKU-CUP-02", "保温杯（黑色 500ml）", 6500, 1, 0, 0);

        when(orderMapper.selectList(any())).thenReturn(List.of(order));
        when(orderItemMapper.selectList(any())).thenReturn(List.of(item1, item2));

        mockMvc.perform(get("/api/orders").param("userId", "U-1001").header("X-Trace-Id", "trc-test-001"))
                .andExpect(status().isOk())
                .andExpect(header().string("X-Trace-Id", "trc-test-001"))
                .andExpect(jsonPath("$[0].orderId").value("ORD-20261201-001"))
                .andExpect(jsonPath("$[0].availableAmountCents").value(21500))
                .andExpect(jsonPath("$[0].productNames[0]").value("保温杯（白色 500ml）"))
                .andExpect(jsonPath("$[0].productNames[1]").value("保温杯（黑色 500ml）"));
    }

    @Test
    void shouldReturnOrderDetailWithAvailableQuantities() throws Exception {
        OrderEntity order = buildOrder("ORD-20261202-002", "U-1001", 19000, 11000, 0);
        OrderItemEntity item1 = buildItem("ITEM-002-A", "ORD-20261202-002", "SKU-TEE-01", "纯棉 T 恤（L 码）", 8000, 2, 1, 0);
        OrderItemEntity item2 = buildItem("ITEM-002-B", "ORD-20261202-002", "SKU-SOCK-01", "运动袜（3 双装）", 3000, 1, 1, 0);

        when(orderMapper.selectById("ORD-20261202-002")).thenReturn(order);
        when(orderItemMapper.selectList(any())).thenReturn(List.of(item1, item2));

        mockMvc.perform(get("/api/orders/ORD-20261202-002").param("userId", "U-1001"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.availableAmountCents").value(8000))
                .andExpect(jsonPath("$.items[0].availableQuantity").value(1))
                .andExpect(jsonPath("$.items[0].availableAmountCents").value(8000))
                .andExpect(jsonPath("$.items[1].availableQuantity").value(0));
    }

    @Test
    void shouldRejectCrossUserOrderAccessWith403() throws Exception {
        OrderEntity otherUserOrder = buildOrder("ORD-20261204-004", "U-2002", 12900, 0, 0);
        when(orderMapper.selectById("ORD-20261204-004")).thenReturn(otherUserOrder);

        mockMvc.perform(get("/api/orders/ORD-20261204-004")
                        .param("userId", "U-1001")
                        .header("X-Trace-Id", "trc-forbidden-001"))
                .andExpect(status().isForbidden())
                .andExpect(jsonPath("$.errorCode").value("ORDER_OWNERSHIP_MISMATCH"))
                .andExpect(jsonPath("$.traceId").value("trc-forbidden-001"));
    }

    @Test
    void shouldReturn404WhenOrderNotFound() throws Exception {
        when(orderMapper.selectById("ORD-MISSING")).thenReturn(null);

        mockMvc.perform(get("/api/orders/ORD-MISSING").param("userId", "U-1001"))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("ORDER_NOT_FOUND"));
    }

    @Test
    void shouldReturnRefundHistoryWithProductNames() throws Exception {
        OrderEntity order = buildOrder("ORD-20261202-002", "U-1001", 19000, 11000, 0);
        OrderItemEntity item1 = buildItem("ITEM-002-A", "ORD-20261202-002", "SKU-TEE-01", "纯棉 T 恤（L 码）", 8000, 2, 1, 0);

        AftersalesTicketEntity ticket = new AftersalesTicketEntity();
        ticket.setTicketId("TKT-20261205-0001");
        ticket.setRequestId("req-hist-0001");
        ticket.setOrderId("ORD-20261202-002");
        ticket.setOrderItemId("ITEM-002-A");
        ticket.setQuantity(1);
        ticket.setRefundAmountCents(8000L);
        ticket.setReasonCode("DISLIKED");
        ticket.setStatus("REFUNDED");
        ticket.setCreatedAt(LocalDateTime.of(2026, 12, 5, 10, 30, 0));

        when(orderMapper.selectById("ORD-20261202-002")).thenReturn(order);
        when(orderItemMapper.selectList(any())).thenReturn(List.of(item1));
        when(ticketMapper.selectList(any())).thenReturn(List.of(ticket));

        mockMvc.perform(get("/api/orders/ORD-20261202-002/refund-history").param("userId", "U-1001"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.orderId").value("ORD-20261202-002"))
                .andExpect(jsonPath("$.tickets[0].ticketId").value("TKT-20261205-0001"))
                .andExpect(jsonPath("$.tickets[0].productName").value("纯棉 T 恤（L 码）"))
                .andExpect(jsonPath("$.tickets[0].refundAmountCents").value(8000))
                .andExpect(jsonPath("$.tickets[0].status").value("REFUNDED"));
    }

    @Test
    void shouldReturnPartialRefundRules() throws Exception {
        mockMvc.perform(get("/api/rules/partial-refund"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.aftersalesWindowDays").value(15))
                .andExpect(jsonPath("$.autoApproveMaxAmountCents").value(10000))
                .andExpect(jsonPath("$.autoApproveMaxDaysSinceDelivered").value(7))
                .andExpect(jsonPath("$.manualReviewReasonCodes[0]").value("DAMAGED"))
                .andExpect(jsonPath("$.eligibleOrderStatuses[0]").value("DELIVERED"));
    }

    private OrderEntity buildOrder(
            String orderId, String userId, long paid, long refunded, long reserved) {
        OrderEntity order = new OrderEntity();
        order.setOrderId(orderId);
        order.setUserId(userId);
        order.setStatus("DELIVERED");
        order.setDeliveredAt(LocalDateTime.of(2026, 12, 6, 14, 0, 0));
        order.setPaidAmountCents(paid);
        order.setRefundedAmountCents(refunded);
        order.setReservedAmountCents(reserved);
        return order;
    }

    private OrderItemEntity buildItem(
            String itemId,
            String orderId,
            String skuId,
            String productName,
            long unitPrice,
            int quantity,
            int refundedQty,
            int reservedQty) {
        OrderItemEntity item = new OrderItemEntity();
        item.setOrderItemId(itemId);
        item.setOrderId(orderId);
        item.setSkuId(skuId);
        item.setProductName(productName);
        item.setUnitPriceCents(unitPrice);
        item.setQuantity(quantity);
        item.setRefundedQuantity(refundedQty);
        item.setReservedQuantity(reservedQty);
        item.setPaidAmountCents(unitPrice * quantity);
        item.setRefundedAmountCents(unitPrice * refundedQty);
        item.setReservedAmountCents(unitPrice * reservedQty);
        return item;
    }
}
