package io.github.aftersales.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.reset;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import io.github.aftersales.service.domain.entity.AftersalesTicketEntity;
import io.github.aftersales.service.domain.entity.OrderEntity;
import io.github.aftersales.service.domain.entity.OrderItemEntity;
import io.github.aftersales.service.dto.CreateTicketRequest;
import io.github.aftersales.service.mapper.AftersalesTicketMapper;
import io.github.aftersales.service.mapper.OrderItemMapper;
import io.github.aftersales.service.mapper.OrderMapper;
import io.github.aftersales.service.service.TicketService;
import java.sql.Timestamp;
import java.time.LocalDateTime;
import java.time.ZoneId;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.http.MediaType;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.TestPropertySource;
import org.springframework.test.context.bean.override.mockito.MockitoSpyBean;
import org.springframework.test.web.servlet.MockMvc;

@SpringBootTest(properties = "refund.approval.required=false")
@AutoConfigureMockMvc
@TestPropertySource(properties = {
        "spring.datasource.url=jdbc:h2:mem:aftersales_api_test;MODE=MySQL;DATABASE_TO_LOWER=TRUE;DB_CLOSE_DELAY=-1",
        "spring.datasource.username=sa",
        "spring.datasource.password=",
        "spring.datasource.driver-class-name=org.h2.Driver",
        "spring.sql.init.mode=always",
        "spring.sql.init.schema-locations=classpath:local/schema.sql",
        "spring.sql.init.data-locations=classpath:local/data.sql"
})
class TicketApiAndTransactionTests {

    @Autowired
    private MockMvc mockMvc;

    @Autowired
    private TicketService ticketService;

    @Autowired
    private OrderMapper orderMapper;

    @Autowired
    private OrderItemMapper orderItemMapper;

    @MockitoSpyBean
    private AftersalesTicketMapper ticketMapper;

    @Autowired
    private JdbcTemplate jdbcTemplate;

    @BeforeEach
    void resetSeedData() {
        reset(ticketMapper);
        jdbcTemplate.execute("DELETE FROM aftersales_tickets");
        jdbcTemplate.execute("DELETE FROM order_items");
        jdbcTemplate.execute("DELETE FROM orders");
        LocalDateTime now = LocalDateTime.now(ZoneId.of("Asia/Shanghai")).withNano(0);
        jdbcTemplate.update("""
                INSERT INTO orders (
                    order_id, user_id, status, delivered_at,
                    paid_amount_cents, refunded_amount_cents, reserved_amount_cents
                ) VALUES
                    ('ORD-20261201-001', 'U-1001', 'DELIVERED', ?, 21500, 0, 0),
                    ('ORD-20261202-002', 'U-1001', 'DELIVERED', ?, 19000, 11000, 0),
                    ('ORD-20261203-003', 'U-1001', 'DELIVERED', ?, 22000, 0, 0)
                """,
                Timestamp.valueOf(now.minusDays(2)),
                Timestamp.valueOf(now.minusDays(4)),
                Timestamp.valueOf(now.minusDays(1)));
        jdbcTemplate.execute("""
                INSERT INTO order_items (
                    order_item_id, order_id, sku_id, product_name, unit_price_cents,
                    quantity, refunded_quantity, reserved_quantity,
                    paid_amount_cents, refunded_amount_cents, reserved_amount_cents
                ) VALUES
                    ('ITEM-001-A', 'ORD-20261201-001', 'SKU-CUP-01', '保温杯（白色 500ml）', 6000, 2, 0, 0, 12000, 0, 0),
                    ('ITEM-002-A', 'ORD-20261202-002', 'SKU-TEE-01', '纯棉 T 恤（L 码）', 8000, 2, 1, 0, 16000, 8000, 0),
                    ('ITEM-003-A', 'ORD-20261203-003', 'SKU-HEADSET-01', '无线降噪耳机（星耀黑）', 18000, 1, 0, 0, 18000, 0, 0)
                """);
        jdbcTemplate.execute("""
                INSERT INTO aftersales_tickets (
                    ticket_id, request_id, request_hash, user_id, order_id, order_item_id,
                    quantity, refund_amount_cents, reason_code, reason_detail, status,
                    review_required, review_reason, trace_id, created_at, refunded_at
                ) VALUES
                    ('TKT-20261205-0001', 'req-hist-0001', 'seed-hash-1', 'U-1001', 'ORD-20261202-002', 'ITEM-002-A',
                     1, 8000, 'DISLIKED', '历史退款', 'REFUNDED', 0, NULL, 'trc-seed-1', '2026-12-05 10:30:00', '2026-12-05 10:35:00')
                """);
    }

    @Test
    void shouldCreateAutoApprovedTicketAndReserveQuotaAndSupportByRequestLookup() throws Exception {
        String body = """
                {
                  "requestId": "req-api-auto-001",
                  "userId": "U-1001",
                  "orderId": "ORD-20261201-001",
                  "orderItemId": "ITEM-001-A",
                  "quantity": 1,
                  "reasonCode": "WRONG_ITEM",
                  "reasonDetail": "寄错了一件白色保温杯"
                }
                """;

        mockMvc.perform(post("/api/tickets")
                        .contentType(MediaType.APPLICATION_JSON)
                        .header("X-Trace-Id", "trc-api-001")
                        .content(body))
                .andExpect(status().isCreated())
                .andExpect(jsonPath("$.requestId").value("req-api-auto-001"))
                .andExpect(jsonPath("$.refundAmountCents").value(6000))
                .andExpect(jsonPath("$.status").value("APPROVED"))
                .andExpect(jsonPath("$.reviewRequired").value(false))
                .andExpect(jsonPath("$.idempotentReplay").value(false))
                .andExpect(jsonPath("$.traceId").value("trc-api-001"))
                .andExpect(jsonPath("$.orderQuotaSnapshot.reservedAmountCents").value(6000))
                .andExpect(jsonPath("$.orderQuotaSnapshot.availableAmountCents").value(15500));

        // 校验数据库两级账本均已预占
        OrderEntity order = orderMapper.selectById("ORD-20261201-001");
        OrderItemEntity item = orderItemMapper.selectById("ITEM-001-A");
        assertThat(order.getReservedAmountCents()).isEqualTo(6000L);
        assertThat(order.availableAmountCents()).isEqualTo(15500L);
        assertThat(item.getReservedQuantity()).isEqualTo(1);
        assertThat(item.getReservedAmountCents()).isEqualTo(6000L);
        assertThat(item.availableQuantity()).isEqualTo(1);

        // 校验按 request_id 反查可命中同一工单
        mockMvc.perform(get("/api/tickets/by-request/req-api-auto-001"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.requestId").value("req-api-auto-001"))
                .andExpect(jsonPath("$.refundAmountCents").value(6000))
                .andExpect(jsonPath("$.status").value("APPROVED"));
    }

    @Test
    void shouldMarkHighAmountTicketAsPendingReview() throws Exception {
        String body = """
                {
                  "requestId": "req-api-review-001",
                  "userId": "U-1001",
                  "orderId": "ORD-20261203-003",
                  "orderItemId": "ITEM-003-A",
                  "quantity": 1,
                  "reasonCode": "WRONG_ITEM",
                  "reasonDetail": "高金额商品申请退货"
                }
                """;

        mockMvc.perform(post("/api/tickets")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(body))
                .andExpect(status().isCreated())
                .andExpect(jsonPath("$.refundAmountCents").value(18000))
                .andExpect(jsonPath("$.status").value("PENDING_REVIEW"))
                .andExpect(jsonPath("$.reviewRequired").value(true))
                .andExpect(jsonPath("$.reviewReason").value("R1_HIGH_AMOUNT"))
                .andExpect(jsonPath("$.orderQuotaSnapshot.reservedAmountCents").value(18000))
                .andExpect(jsonPath("$.orderQuotaSnapshot.availableAmountCents").value(4000));
    }

    @Test
    void shouldRejectOverQuotaRequestWithoutChangingQuotaOrTicketCount() throws Exception {
        String body = """
                {
                  "requestId": "req-api-over-001",
                  "userId": "U-1001",
                  "orderId": "ORD-20261202-002",
                  "orderItemId": "ITEM-002-A",
                  "quantity": 2,
                  "reasonCode": "WRONG_ITEM",
                  "reasonDetail": "超额申请 2 件"
                }
                """;

        mockMvc.perform(post("/api/tickets")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(body))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("INSUFFICIENT_REFUND_QUOTA"))
                .andExpect(jsonPath("$.details.requestedQuantity").value(2))
                .andExpect(jsonPath("$.details.availableQuantity").value(1));

        // 订单与明细额度保持不变
        OrderEntity order = orderMapper.selectById("ORD-20261202-002");
        OrderItemEntity item = orderItemMapper.selectById("ITEM-002-A");
        assertThat(order.getReservedAmountCents()).isEqualTo(0L);
        assertThat(order.availableAmountCents()).isEqualTo(8000L);
        assertThat(item.getReservedQuantity()).isEqualTo(0);
        assertThat(item.availableQuantity()).isEqualTo(1);

        // 未新增工单，按 request_id 反查返回 404
        mockMvc.perform(get("/api/tickets/by-request/req-api-over-001"))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("TICKET_NOT_FOUND"));
    }

    @Test
    void shouldRollbackReservedQuotaWhenTicketInsertFails() {
        // 模拟写入工单表时发生数据库异常
        doThrow(new RuntimeException("Simulated ticket insert failure"))
                .when(ticketMapper)
                .insert(any(AftersalesTicketEntity.class));

        CreateTicketRequest request = new CreateTicketRequest(
                "req-api-rollback-001",
                "U-1001",
                "ORD-20261201-001",
                "ITEM-001-A",
                1,
                "WRONG_ITEM",
                "测试工单写入失败时的事务回滚");

        assertThatThrownBy(() -> ticketService.createTicket(request))
                .isInstanceOf(RuntimeException.class)
                .hasMessageContaining("Simulated ticket insert failure");

        // 验证订单级和明细级预占额度全部随事务回滚为 0
        OrderEntity orderAfter = orderMapper.selectById("ORD-20261201-001");
        OrderItemEntity itemAfter = orderItemMapper.selectById("ITEM-001-A");
        assertThat(orderAfter.getReservedAmountCents()).isEqualTo(0L);
        assertThat(orderAfter.availableAmountCents()).isEqualTo(21500L);
        assertThat(itemAfter.getReservedQuantity()).isEqualTo(0);
        assertThat(itemAfter.getReservedAmountCents()).isEqualTo(0L);
        assertThat(itemAfter.availableQuantity()).isEqualTo(2);

        // 验证工单表中没有落库记录
        Long count = ticketMapper.selectCount(
                new LambdaQueryWrapper<AftersalesTicketEntity>()
                        .eq(AftersalesTicketEntity::getRequestId, "req-api-rollback-001"));
        assertThat(count).isEqualTo(0L);
    }
}
