package io.github.aftersales.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.hamcrest.Matchers.containsInAnyOrder;
import static org.hamcrest.Matchers.empty;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.github.aftersales.service.common.ApiException;
import io.github.aftersales.service.domain.entity.OrderEntity;
import io.github.aftersales.service.domain.entity.OrderItemEntity;
import io.github.aftersales.service.dto.ReviewTicketRequest;
import io.github.aftersales.service.dto.TicketResponse;
import io.github.aftersales.service.mapper.OrderItemMapper;
import io.github.aftersales.service.mapper.OrderMapper;
import io.github.aftersales.service.service.TicketService;
import java.sql.Timestamp;
import java.time.LocalDateTime;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.Callable;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.TestPropertySource;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.MvcResult;

@SpringBootTest(properties = "refund.approval.required=false")
@AutoConfigureMockMvc
@TestPropertySource(properties = {
        "spring.datasource.url=jdbc:h2:mem:aftersales_review_test;MODE=MySQL;DATABASE_TO_LOWER=TRUE;DB_CLOSE_DELAY=-1",
        "spring.datasource.username=sa",
        "spring.datasource.password=",
        "spring.datasource.driver-class-name=org.h2.Driver",
        "spring.sql.init.mode=always",
        "spring.sql.init.schema-locations=classpath:local/schema.sql",
        "spring.sql.init.data-locations=classpath:local/data.sql"
})
class TicketReviewAndRefundTests {

    @Autowired
    private MockMvc mockMvc;

    @Autowired
    private ObjectMapper objectMapper;

    @Autowired
    private TicketService ticketService;

    @Autowired
    private OrderMapper orderMapper;

    @Autowired
    private OrderItemMapper orderItemMapper;

    @Autowired
    private JdbcTemplate jdbcTemplate;

    @BeforeEach
    void resetSeedData() {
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
                    ('ORD-20261203-003', 'U-1001', 'DELIVERED', ?, 22000, 0, 0)
                """,
                Timestamp.valueOf(now.minusDays(2)),
                Timestamp.valueOf(now.minusDays(1)));
        jdbcTemplate.execute("""
                INSERT INTO order_items (
                    order_item_id, order_id, sku_id, product_name, unit_price_cents,
                    quantity, refunded_quantity, reserved_quantity,
                    paid_amount_cents, refunded_amount_cents, reserved_amount_cents
                ) VALUES
                    ('ITEM-001-A', 'ORD-20261201-001', 'SKU-CUP-01', '保温杯（白色 500ml）', 6000, 2, 0, 0, 12000, 0, 0),
                    ('ITEM-003-A', 'ORD-20261203-003', 'SKU-HEADSET-01', '无线降噪耳机（星耀黑）', 18000, 1, 0, 0, 18000, 0, 0)
                """);
    }

    @Test
    void shouldApprovePendingTicketAndCompleteSimulatedRefund() throws Exception {
        String ticketId = createPendingReviewTicket("req-review-approve-001", "ORD-20261203-003", "ITEM-003-A", "DAMAGED");

        // 1. 人工审核通过：PENDING_REVIEW -> APPROVED，额度保持 reserved 不变
        mockMvc.perform(post("/api/tickets/{ticketId}/review", ticketId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "decision": "APPROVE",
                                  "reviewer": "admin-01",
                                  "comment": "核验破损照片属实，同意退款"
                                }
                                """))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.ticketId").value(ticketId))
                .andExpect(jsonPath("$.status").value("APPROVED"))
                .andExpect(jsonPath("$.reviewer").value("admin-01"))
                .andExpect(jsonPath("$.reviewComment").value("核验破损照片属实，同意退款"))
                .andExpect(jsonPath("$.reviewedAt").isNotEmpty())
                .andExpect(jsonPath("$.refundedAt").isEmpty())
                .andExpect(jsonPath("$.orderQuotaSnapshot.reservedAmountCents").value(18000))
                .andExpect(jsonPath("$.orderQuotaSnapshot.refundedAmountCents").value(0))
                .andExpect(jsonPath("$.orderQuotaSnapshot.availableAmountCents").value(4000));

        // 2. 模拟退款完成：APPROVED -> REFUNDED，两级账本 reserved -> refunded，available 不变
        mockMvc.perform(post("/api/tickets/{ticketId}/simulate-refund", ticketId))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.ticketId").value(ticketId))
                .andExpect(jsonPath("$.status").value("REFUNDED"))
                .andExpect(jsonPath("$.refundedAt").isNotEmpty())
                .andExpect(jsonPath("$.orderQuotaSnapshot.reservedAmountCents").value(0))
                .andExpect(jsonPath("$.orderQuotaSnapshot.refundedAmountCents").value(18000))
                .andExpect(jsonPath("$.orderQuotaSnapshot.availableAmountCents").value(4000));

        OrderEntity order = orderMapper.selectById("ORD-20261203-003");
        OrderItemEntity item = orderItemMapper.selectById("ITEM-003-A");
        assertThat(order.getReservedAmountCents()).isEqualTo(0L);
        assertThat(order.getRefundedAmountCents()).isEqualTo(18000L);
        assertThat(order.availableAmountCents()).isEqualTo(4000L);
        assertThat(item.getReservedQuantity()).isEqualTo(0);
        assertThat(item.getRefundedQuantity()).isEqualTo(1);
        assertThat(item.getReservedAmountCents()).isEqualTo(0L);
        assertThat(item.getRefundedAmountCents()).isEqualTo(18000L);
        assertThat(item.availableQuantity()).isEqualTo(0);
    }

    @Test
    void shouldRejectPendingTicketAndReleaseReservedQuotaForFutureApplications() throws Exception {
        String ticketId = createPendingReviewTicket("req-review-reject-001", "ORD-20261203-003", "ITEM-003-A", "DAMAGED");

        // 审核拒绝：PENDING_REVIEW -> REJECTED，并释放两级预占额度
        mockMvc.perform(post("/api/tickets/{ticketId}/review", ticketId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "decision": "REJECT",
                                  "reviewer": "admin-02",
                                  "comment": "凭证不清晰，驳回申请"
                                }
                                """))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.status").value("REJECTED"))
                .andExpect(jsonPath("$.reviewer").value("admin-02"))
                .andExpect(jsonPath("$.reviewComment").value("凭证不清晰，驳回申请"))
                .andExpect(jsonPath("$.reviewedAt").isNotEmpty())
                .andExpect(jsonPath("$.orderQuotaSnapshot.reservedAmountCents").value(0))
                .andExpect(jsonPath("$.orderQuotaSnapshot.refundedAmountCents").value(0))
                .andExpect(jsonPath("$.orderQuotaSnapshot.availableAmountCents").value(22000));

        OrderEntity order = orderMapper.selectById("ORD-20261203-003");
        OrderItemEntity item = orderItemMapper.selectById("ITEM-003-A");
        assertThat(order.getReservedAmountCents()).isEqualTo(0L);
        assertThat(order.availableAmountCents()).isEqualTo(22000L);
        assertThat(item.getReservedQuantity()).isEqualTo(0);
        assertThat(item.getReservedAmountCents()).isEqualTo(0L);
        assertThat(item.availableQuantity()).isEqualTo(1);

        // 释放额度后，允许用户重新提交新的退款申请
        String retryTicketId = createPendingReviewTicket("req-review-reject-retry-002", "ORD-20261203-003", "ITEM-003-A", "QUALITY_ISSUE");
        assertThat(retryTicketId).isNotEqualTo(ticketId);
    }

    @Test
    void shouldRejectDuplicateReviewsAndInvalidStateTransitionsWithClearDetails() throws Exception {
        String pendingTicketId = createPendingReviewTicket("req-review-invalid-001", "ORD-20261201-001", "ITEM-001-A", "DAMAGED");

        // 1. PENDING_REVIEW 直接调用 simulate-refund -> 409
        mockMvc.perform(post("/api/tickets/{ticketId}/simulate-refund", pendingTicketId))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("INVALID_TICKET_STATUS_TRANSITION"))
                .andExpect(jsonPath("$.details.currentStatus").value("PENDING_REVIEW"))
                .andExpect(jsonPath("$.details.attemptedAction").value("SIMULATE_REFUND"))
                .andExpect(jsonPath("$.details.allowedActions", containsInAnyOrder("REVIEW_APPROVE", "REVIEW_REJECT")));

        // 2. 审核通过后变为 APPROVED，再重复审核 -> 409
        mockMvc.perform(post("/api/tickets/{ticketId}/review", pendingTicketId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "decision": "APPROVE",
                                  "reviewer": "admin-01",
                                  "comment": "通过"
                                }
                                """))
                .andExpect(status().isOk());

        mockMvc.perform(post("/api/tickets/{ticketId}/review", pendingTicketId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "decision": "REJECT",
                                  "reviewer": "admin-02",
                                  "comment": "重复审核"
                                }
                                """))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("INVALID_TICKET_STATUS_TRANSITION"))
                .andExpect(jsonPath("$.details.currentStatus").value("APPROVED"))
                .andExpect(jsonPath("$.details.allowedActions", containsInAnyOrder("SIMULATE_REFUND")));

        // 3. 模拟退款后变为 REFUNDED，再次审核或再次模拟退款 -> 409，且不重复变动额度
        mockMvc.perform(post("/api/tickets/{ticketId}/simulate-refund", pendingTicketId))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.status").value("REFUNDED"));

        mockMvc.perform(post("/api/tickets/{ticketId}/simulate-refund", pendingTicketId))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("INVALID_TICKET_STATUS_TRANSITION"))
                .andExpect(jsonPath("$.details.currentStatus").value("REFUNDED"))
                .andExpect(jsonPath("$.details.allowedActions", empty()));

        mockMvc.perform(post("/api/tickets/{ticketId}/review", pendingTicketId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "decision": "APPROVE",
                                  "reviewer": "admin-03"
                                }
                                """))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("INVALID_TICKET_STATUS_TRANSITION"))
                .andExpect(jsonPath("$.details.currentStatus").value("REFUNDED"));

        // 4. REJECTED 状态再次审核或模拟退款 -> 409，不重复释放额度
        String rejectedTicketId = createPendingReviewTicket("req-review-invalid-002", "ORD-20261203-003", "ITEM-003-A", "DAMAGED");
        mockMvc.perform(post("/api/tickets/{ticketId}/review", rejectedTicketId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "decision": "REJECT",
                                  "reviewer": "admin-01"
                                }
                                """))
                .andExpect(status().isOk());

        mockMvc.perform(post("/api/tickets/{ticketId}/review", rejectedTicketId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "decision": "REJECT",
                                  "reviewer": "admin-02"
                                }
                                """))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("INVALID_TICKET_STATUS_TRANSITION"))
                .andExpect(jsonPath("$.details.currentStatus").value("REJECTED"))
                .andExpect(jsonPath("$.details.allowedActions", empty()));

        mockMvc.perform(post("/api/tickets/{ticketId}/simulate-refund", rejectedTicketId))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("INVALID_TICKET_STATUS_TRANSITION"))
                .andExpect(jsonPath("$.details.currentStatus").value("REJECTED"));

        OrderEntity order3 = orderMapper.selectById("ORD-20261203-003");
        assertThat(order3.getReservedAmountCents()).isEqualTo(0L);
        assertThat(order3.getRefundedAmountCents()).isEqualTo(0L);
        assertThat(order3.availableAmountCents()).isEqualTo(22000L);
    }

    @Test
    void shouldValidateParametersAndReturnNotFoundForMissingTicket() throws Exception {
        mockMvc.perform(post("/api/tickets/{ticketId}/review", "TKT-NOT-EXIST")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "decision": "APPROVE",
                                  "reviewer": "admin-01"
                                }
                                """))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("TICKET_NOT_FOUND"));

        mockMvc.perform(post("/api/tickets/{ticketId}/simulate-refund", "TKT-NOT-EXIST"))
                .andExpect(status().isNotFound())
                .andExpect(jsonPath("$.errorCode").value("TICKET_NOT_FOUND"));

        String ticketId = createPendingReviewTicket("req-review-validate-001", "ORD-20261203-003", "ITEM-003-A", "DAMAGED");

        mockMvc.perform(post("/api/tickets/{ticketId}/review", ticketId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "decision": "MAYBE",
                                  "reviewer": "admin-01"
                                }
                                """))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("INVALID_REQUEST_PARAMETER"));

        mockMvc.perform(post("/api/tickets/{ticketId}/review", ticketId)
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "decision": "APPROVE",
                                  "reviewer": "   "
                                }
                                """))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.errorCode").value("INVALID_REQUEST_PARAMETER"));
    }

    @Test
    void shouldAllowOnlyOneConcurrentRejectWithoutDoubleReleasingQuota() throws Exception {
        String ticketId = createPendingReviewTicket("req-review-conc-reject", "ORD-20261203-003", "ITEM-003-A", "DAMAGED");

        int threads = 6;
        List<Outcome> outcomes = runConcurrently(threads, i -> ticketService.reviewTicket(
                ticketId,
                new ReviewTicketRequest("REJECT", "admin-" + i, "并发拒绝-" + i)));

        List<TicketResponse> successes = outcomes.stream()
                .filter(o -> o.response() != null)
                .map(Outcome::response)
                .toList();
        List<ApiException> conflicts = outcomes.stream()
                .filter(o -> o.error() instanceof ApiException)
                .map(o -> (ApiException) o.error())
                .toList();

        assertThat(successes).hasSize(1);
        assertThat(successes.get(0).status()).isEqualTo("REJECTED");
        assertThat(conflicts).hasSize(threads - 1);
        assertThat(conflicts).allSatisfy(ex -> {
            assertThat(ex.getStatus()).isEqualTo(HttpStatus.CONFLICT);
            assertThat(ex.getErrorCode()).isEqualTo("INVALID_TICKET_STATUS_TRANSITION");
        });

        OrderEntity order = orderMapper.selectById("ORD-20261203-003");
        OrderItemEntity item = orderItemMapper.selectById("ITEM-003-A");
        assertThat(order.getReservedAmountCents()).isEqualTo(0L);
        assertThat(item.getReservedQuantity()).isEqualTo(0);
    }

    @Test
    void shouldAllowOnlyOneConcurrentSimulateRefund() throws Exception {
        String ticketId = createAutoApprovedTicket("req-review-conc-refund", "ORD-20261201-001", "ITEM-001-A");

        int threads = 6;
        List<Outcome> outcomes = runConcurrently(threads, i -> ticketService.simulateRefund(ticketId));

        List<TicketResponse> successes = outcomes.stream()
                .filter(o -> o.response() != null)
                .map(Outcome::response)
                .toList();
        List<ApiException> conflicts = outcomes.stream()
                .filter(o -> o.error() instanceof ApiException)
                .map(o -> (ApiException) o.error())
                .toList();

        assertThat(successes).hasSize(1);
        assertThat(successes.get(0).status()).isEqualTo("REFUNDED");
        assertThat(conflicts).hasSize(threads - 1);
        assertThat(conflicts).allSatisfy(ex -> {
            assertThat(ex.getStatus()).isEqualTo(HttpStatus.CONFLICT);
            assertThat(ex.getErrorCode()).isEqualTo("INVALID_TICKET_STATUS_TRANSITION");
        });

        OrderEntity order = orderMapper.selectById("ORD-20261201-001");
        OrderItemEntity item = orderItemMapper.selectById("ITEM-001-A");
        assertThat(order.getReservedAmountCents()).isEqualTo(0L);
        assertThat(order.getRefundedAmountCents()).isEqualTo(6000L);
        assertThat(item.getReservedQuantity()).isEqualTo(0);
        assertThat(item.getRefundedQuantity()).isEqualTo(1);
    }

    private String createPendingReviewTicket(
            String requestId, String orderId, String orderItemId, String reasonCode) throws Exception {
        String body = """
                {
                  "requestId": "%s",
                  "userId": "U-1001",
                  "orderId": "%s",
                  "orderItemId": "%s",
                  "quantity": 1,
                  "reasonCode": "%s",
                  "reasonDetail": "测试人工审核工单"
                }
                """.formatted(requestId, orderId, orderItemId, reasonCode);

        MvcResult result = mockMvc.perform(post("/api/tickets")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(body))
                .andExpect(status().isCreated())
                .andExpect(jsonPath("$.status").value("PENDING_REVIEW"))
                .andReturn();

        JsonNode json = objectMapper.readTree(result.getResponse().getContentAsString());
        return json.get("ticketId").asText();
    }

    private String createAutoApprovedTicket(String requestId, String orderId, String orderItemId) throws Exception {
        String body = """
                {
                  "requestId": "%s",
                  "userId": "U-1001",
                  "orderId": "%s",
                  "orderItemId": "%s",
                  "quantity": 1,
                  "reasonCode": "WRONG_ITEM",
                  "reasonDetail": "测试自动通过工单"
                }
                """.formatted(requestId, orderId, orderItemId);

        MvcResult result = mockMvc.perform(post("/api/tickets")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(body))
                .andExpect(status().isCreated())
                .andExpect(jsonPath("$.status").value("APPROVED"))
                .andReturn();

        JsonNode json = objectMapper.readTree(result.getResponse().getContentAsString());
        return json.get("ticketId").asText();
    }

    private List<Outcome> runConcurrently(int threads, IntTask task) throws Exception {
        ExecutorService pool = Executors.newFixedThreadPool(threads);
        CountDownLatch readyLatch = new CountDownLatch(threads);
        CountDownLatch startLatch = new CountDownLatch(1);
        try {
            List<Future<Outcome>> futures = new ArrayList<>();
            for (int i = 0; i < threads; i++) {
                final int index = i;
                Callable<Outcome> worker = () -> {
                    readyLatch.countDown();
                    startLatch.await(10, TimeUnit.SECONDS);
                    try {
                        return new Outcome(task.run(index), null);
                    } catch (Throwable ex) {
                        return new Outcome(null, ex);
                    }
                };
                futures.add(pool.submit(worker));
            }
            assertThat(readyLatch.await(10, TimeUnit.SECONDS)).isTrue();
            startLatch.countDown();

            List<Outcome> outcomes = new ArrayList<>();
            for (Future<Outcome> future : futures) {
                outcomes.add(future.get(15, TimeUnit.SECONDS));
            }
            return outcomes;
        } finally {
            pool.shutdownNow();
        }
    }

    @FunctionalInterface
    private interface IntTask {
        TicketResponse run(int index);
    }

    private record Outcome(TicketResponse response, Throwable error) {
    }
}
