package io.github.aftersales.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import io.github.aftersales.service.common.ApiException;
import io.github.aftersales.service.domain.entity.AftersalesTicketEntity;
import io.github.aftersales.service.domain.entity.OrderEntity;
import io.github.aftersales.service.domain.entity.OrderItemEntity;
import io.github.aftersales.service.dto.CreateTicketRequest;
import io.github.aftersales.service.dto.TicketResponse;
import io.github.aftersales.service.mapper.AftersalesTicketMapper;
import io.github.aftersales.service.mapper.OrderItemMapper;
import io.github.aftersales.service.mapper.OrderMapper;
import io.github.aftersales.service.service.TicketService;
import java.sql.Timestamp;
import java.time.LocalDateTime;
import java.time.ZoneId;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.stream.Collectors;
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
        "spring.datasource.url=jdbc:h2:mem:aftersales_idempotency_test;MODE=MySQL;DATABASE_TO_LOWER=TRUE;DB_CLOSE_DELAY=-1",
        "spring.datasource.username=sa",
        "spring.datasource.password=",
        "spring.datasource.driver-class-name=org.h2.Driver",
        "spring.sql.init.mode=always",
        "spring.sql.init.schema-locations=classpath:local/schema.sql",
        "spring.sql.init.data-locations=classpath:local/data.sql"
})
class TicketIdempotencyAndConcurrencyTests {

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
    private AftersalesTicketMapper ticketMapper;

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
    }

    @Autowired
    private io.github.aftersales.service.service.RuleQueryService rules;

    @Test
    void quoteAndCreationReadTheSameThresholds() {
        try {
            rules.updateThresholds(15,100,7);
            assertThat(rules.getPartialRefundRule().autoApproveMaxAmountCents()).isEqualTo(100);
            var quote = ticketService.quote("U-1001","ORD-20261201-001","ITEM-001-A",1,"WRONG_ITEM");
            assertThat(quote.reviewReasons()).contains("R1_HIGH_AMOUNT");
            var ticket = ticketService.createTicket(new CreateTicketRequest("quote-threshold","U-1001",
                    "ORD-20261201-001","ITEM-001-A",1,"WRONG_ITEM",null,null,null,quote.amountCents()));
            assertThat(ticket.status()).isEqualTo("PENDING_REVIEW");
        } finally {
            jdbcTemplate.update("DELETE FROM refund_rule");
        }
    }

    @Test
    void committedReplayDoesNotWaitForOrderWriteLock() throws Exception {
        var request = new CreateTicketRequest("replay-during-lock", "U-1001", "ORD-20261201-001",
                "ITEM-001-A", 1, "WRONG_ITEM", null);
        var original = ticketService.createTicket(request);
        try (var connection = jdbcTemplate.getDataSource().getConnection()) {
            connection.setAutoCommit(false);
            try (var statement = connection.prepareStatement(
                    "SELECT order_id FROM orders WHERE order_id=? FOR UPDATE")) {
                statement.setString(1, request.orderId());
                try (var rows = statement.executeQuery()) {
                    assertThat(rows.next()).isTrue();
                    for (var outcome : runConcurrently(100, i -> ticketService.createTicket(request))) {
                        assertThat(outcome.error()).isNull();
                        assertThat(outcome.response().ticketId()).isEqualTo(original.ticketId());
                    }
                    var replay = ticketService.createTicket(request);
                    assertThat(replay.idempotentReplay()).isTrue();
                    assertThat(replay.ticketId()).isEqualTo(original.ticketId());
                    assertThat(replay.refundAmountCents()).isEqualTo(original.refundAmountCents());
                }
            } finally {
                connection.rollback();
            }
        }
    }

    @Test
    void shouldReplayExistingTicketWithoutDoubleReservingQuota() throws Exception {
        String body = """
                {
                  "requestId": "req-idempotency-replay-001",
                  "userId": "U-1001",
                  "orderId": "ORD-20261201-001",
                  "orderItemId": "ITEM-001-A",
                  "quantity": 1,
                  "reasonCode": "WRONG_ITEM",
                  "reasonDetail": "首次提交"
                }
                """;

        MvcResult firstResult = mockMvc.perform(post("/api/tickets")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(body))
                .andExpect(status().isCreated())
                .andExpect(jsonPath("$.idempotentReplay").value(false))
                .andExpect(jsonPath("$.refundAmountCents").value(6000))
                .andExpect(jsonPath("$.orderQuotaSnapshot.reservedAmountCents").value(6000))
                .andReturn();

        JsonNode firstJson = objectMapper.readTree(firstResult.getResponse().getContentAsString());
        String ticketId = firstJson.get("ticketId").asText();

        // 相同 requestId 与相同核心参数重放 -> 200 OK 且返回同一张工单
        mockMvc.perform(post("/api/tickets")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(body))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.ticketId").value(ticketId))
                .andExpect(jsonPath("$.idempotentReplay").value(true))
                .andExpect(jsonPath("$.orderQuotaSnapshot.reservedAmountCents").value(6000));

        Long ticketCount = ticketMapper.selectCount(
                new LambdaQueryWrapper<AftersalesTicketEntity>()
                        .eq(AftersalesTicketEntity::getRequestId, "req-idempotency-replay-001"));
        OrderEntity order = orderMapper.selectById("ORD-20261201-001");
        OrderItemEntity item = orderItemMapper.selectById("ITEM-001-A");

        assertThat(ticketCount).isEqualTo(1L);
        assertThat(order.getReservedAmountCents()).isEqualTo(6000L);
        assertThat(item.getReservedQuantity()).isEqualTo(1);
    }

    @Test
    void shouldReturnConflictWhenSameRequestIdHasDifferentPayload() throws Exception {
        String originalBody = """
                {
                  "requestId": "req-idempotency-conflict-001",
                  "userId": "U-1001",
                  "orderId": "ORD-20261201-001",
                  "orderItemId": "ITEM-001-A",
                  "quantity": 1,
                  "reasonCode": "WRONG_ITEM",
                  "reasonDetail": "原始申请"
                }
                """;
        mockMvc.perform(post("/api/tickets")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(originalBody))
                .andExpect(status().isCreated());

        // 同一个 requestId 但修改了数量（1 -> 2）
        String changedQtyBody = """
                {
                  "requestId": "req-idempotency-conflict-001",
                  "userId": "U-1001",
                  "orderId": "ORD-20261201-001",
                  "orderItemId": "ITEM-001-A",
                  "quantity": 2,
                  "reasonCode": "WRONG_ITEM",
                  "reasonDetail": "篡改数量"
                }
                """;
        mockMvc.perform(post("/api/tickets")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(changedQtyBody))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("IDEMPOTENCY_CONFLICT"));

        // 同一个 requestId 但换成了别的订单
        String changedOrderBody = """
                {
                  "requestId": "req-idempotency-conflict-001",
                  "userId": "U-1001",
                  "orderId": "ORD-20261203-003",
                  "orderItemId": "ITEM-003-A",
                  "quantity": 1,
                  "reasonCode": "WRONG_ITEM",
                  "reasonDetail": "篡改订单"
                }
                """;
        mockMvc.perform(post("/api/tickets")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content(changedOrderBody))
                .andExpect(status().isConflict())
                .andExpect(jsonPath("$.errorCode").value("IDEMPOTENCY_CONFLICT"));

        OrderEntity order1 = orderMapper.selectById("ORD-20261201-001");
        OrderEntity order3 = orderMapper.selectById("ORD-20261203-003");
        assertThat(order1.getReservedAmountCents()).isEqualTo(6000L);
        assertThat(order3.getReservedAmountCents()).isEqualTo(0L);
    }

    @Test
    void shouldCreateOnlyOneTicketUnderConcurrentDuplicateSubmissions() throws Exception {
        int threads = 100;
        CreateTicketRequest duplicateRequest = new CreateTicketRequest(
                "req-idempotency-conc-dup-001",
                "U-1001",
                "ORD-20261201-001",
                "ITEM-001-A",
                1,
                "WRONG_ITEM",
                "并发重复提交");

        List<Outcome> outcomes = runConcurrently(threads, i -> ticketService.createTicket(duplicateRequest));

        List<TicketResponse> successes = outcomes.stream()
                .filter(o -> o.response() != null)
                .map(Outcome::response)
                .toList();
        assertThat(successes).hasSize(threads);

        Set<String> distinctTicketIds = successes.stream()
                .map(TicketResponse::ticketId)
                .collect(Collectors.toSet());
        long createdCount = successes.stream().filter(r -> !r.idempotentReplay()).count();
        long replayCount = successes.stream().filter(TicketResponse::idempotentReplay).count();

        assertThat(distinctTicketIds).hasSize(1);
        assertThat(createdCount).isEqualTo(1L);
        assertThat(replayCount).isEqualTo(threads - 1L);

        OrderEntity order = orderMapper.selectById("ORD-20261201-001");
        OrderItemEntity item = orderItemMapper.selectById("ITEM-001-A");
        assertThat(order.getReservedAmountCents()).isEqualTo(6000L);
        assertThat(item.getReservedQuantity()).isEqualTo(1);
    }

    @Test
    void shouldHandleConcurrentSameRequestIdAcrossDifferentOrdersWithoutLeakingQuota() throws Exception {
        CreateTicketRequest reqOrder1 = new CreateTicketRequest(
                "req-idempotency-conc-cross-001",
                "U-1001",
                "ORD-20261201-001",
                "ITEM-001-A",
                1,
                "WRONG_ITEM",
                "跨单同 requestId - 订单1");
        CreateTicketRequest reqOrder3 = new CreateTicketRequest(
                "req-idempotency-conc-cross-001",
                "U-1001",
                "ORD-20261203-003",
                "ITEM-003-A",
                1,
                "WRONG_ITEM",
                "跨单同 requestId - 订单3");

        List<Outcome> outcomes = runConcurrently(2, i -> ticketService.createTicket(i == 0 ? reqOrder1 : reqOrder3));

        List<TicketResponse> successes = outcomes.stream()
                .filter(o -> o.response() != null)
                .map(Outcome::response)
                .toList();
        List<ApiException> conflicts = outcomes.stream()
                .filter(o -> o.error() instanceof ApiException)
                .map(o -> (ApiException) o.error())
                .toList();

        assertThat(successes).hasSize(1);
        assertThat(conflicts).hasSize(1);
        assertThat(conflicts.get(0).getStatus()).isEqualTo(HttpStatus.CONFLICT);
        assertThat(conflicts.get(0).getErrorCode()).isEqualTo("IDEMPOTENCY_CONFLICT");

        // 赢的那笔预占额度，输的那笔事务回滚后预占额度必须为 0
        String winningOrderId = successes.get(0).orderId();
        String losingOrderId = winningOrderId.equals("ORD-20261201-001") ? "ORD-20261203-003" : "ORD-20261201-001";
        assertThat(orderMapper.selectById(losingOrderId).getReservedAmountCents()).isEqualTo(0L);
    }

    @Test
    void shouldNeverOverReserveQuotaUnderConcurrentDistinctRequests() throws Exception {
        int threads = 100;
        // ITEM-001-A 只有 2 件可退（单价 6000 分），8 个不同 requestId 同时各退 1 件
        List<Outcome> outcomes = runConcurrently(threads, i -> ticketService.createTicket(new CreateTicketRequest(
                "req-idempotency-race-" + i,
                "U-1001",
                "ORD-20261201-001",
                "ITEM-001-A",
                1,
                "WRONG_ITEM",
                "并发抢额度-" + i)));

        List<TicketResponse> successes = outcomes.stream()
                .filter(o -> o.response() != null)
                .map(Outcome::response)
                .toList();
        List<ApiException> quotaRejections = outcomes.stream()
                .filter(o -> o.error() instanceof ApiException)
                .map(o -> (ApiException) o.error())
                .toList();

        assertThat(successes).hasSize(2);
        assertThat(quotaRejections).hasSize(threads - 2);
        assertThat(quotaRejections).allSatisfy(ex -> {
            assertThat(ex.getStatus()).isEqualTo(HttpStatus.CONFLICT);
            assertThat(ex.getErrorCode()).isEqualTo("INSUFFICIENT_REFUND_QUOTA");
        });

        Long ticketCount = ticketMapper.selectCount(
                new LambdaQueryWrapper<AftersalesTicketEntity>()
                        .eq(AftersalesTicketEntity::getOrderId, "ORD-20261201-001"));
        OrderEntity order = orderMapper.selectById("ORD-20261201-001");
        OrderItemEntity item = orderItemMapper.selectById("ITEM-001-A");

        assertThat(ticketCount).isEqualTo(2L);
        assertThat(item.getReservedQuantity()).isEqualTo(2);
        assertThat(item.getReservedAmountCents()).isEqualTo(12000L);
        assertThat(item.availableQuantity()).isEqualTo(0);
        assertThat(order.getReservedAmountCents()).isEqualTo(12000L);
        assertThat(order.availableAmountCents()).isEqualTo(9500L);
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
