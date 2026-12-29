package io.github.aftersales.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import io.github.aftersales.service.config.DemoFaultProperties;
import java.sql.Timestamp;
import java.time.LocalDateTime;
import java.time.ZoneId;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.system.CapturedOutput;
import org.springframework.boot.test.system.OutputCaptureExtension;
import org.springframework.http.MediaType;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.TestPropertySource;
import org.springframework.test.web.servlet.MockMvc;

@SpringBootTest(properties = "refund.approval.required=false")
@AutoConfigureMockMvc
@ExtendWith(OutputCaptureExtension.class)
@TestPropertySource(properties = {
        "spring.datasource.url=jdbc:h2:mem:aftersales_trace_test;MODE=MySQL;DATABASE_TO_LOWER=TRUE;DB_CLOSE_DELAY=-1",
        "spring.datasource.username=sa",
        "spring.datasource.password=",
        "spring.datasource.driver-class-name=org.h2.Driver",
        "spring.sql.init.mode=always",
        "spring.sql.init.schema-locations=classpath:local/schema.sql",
        "spring.sql.init.data-locations=classpath:local/data.sql",
        "aftersales.demo.enabled=true",
        "aftersales.demo.post-commit-delay-ms=450"
})
class TicketPostCommitDelayAndTraceTests {

    @Autowired
    private MockMvc mockMvc;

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
                    ('ORD-20261201-001', 'U-1001', 'DELIVERED', ?, 21500, 0, 0)
                """,
                Timestamp.valueOf(now.minusDays(2)));
        jdbcTemplate.execute("""
                INSERT INTO order_items (
                    order_item_id, order_id, sku_id, product_name, unit_price_cents,
                    quantity, refunded_quantity, reserved_quantity,
                    paid_amount_cents, refunded_amount_cents, reserved_amount_cents
                ) VALUES
                    ('ITEM-001-C', 'ORD-20261201-001', 'SKU-BRUSH-01', '杯刷', 1500, 1, 0, 0, 1500, 0, 0)
                """);
    }

    @Test
    void shouldCommitBeforeDelayingResponseAndLogSameTraceId(CapturedOutput output) throws Exception {
        String traceId = "trc-trace-demo-001";
        String requestId = "req-trace-delay-001";
        String body = """
                {
                  "requestId": "%s",
                  "userId": "U-1001",
                  "orderId": "ORD-20261201-001",
                  "orderItemId": "ITEM-001-C",
                  "quantity": 1,
                  "reasonCode": "WRONG_ITEM",
                  "reasonDetail": "提交后延迟响应测试"
                }
                """.formatted(requestId);

        long startMs = System.currentTimeMillis();
        CompletableFuture<Long> postElapsedFuture = CompletableFuture.supplyAsync(() -> {
            try {
                mockMvc.perform(post("/api/tickets")
                                .contentType(MediaType.APPLICATION_JSON)
                                .header("X-Trace-Id", traceId)
                                .content(body))
                        .andExpect(status().isCreated())
                        .andExpect(header().string("X-Trace-Id", traceId))
                        .andExpect(jsonPath("$.requestId").value(requestId))
                        .andExpect(jsonPath("$.traceId").value(traceId))
                        .andExpect(jsonPath("$.idempotentReplay").value(false));
                return System.currentTimeMillis() - startMs;
            } catch (Exception ex) {
                throw new RuntimeException(ex);
            }
        });

        // 在 POST 延迟返回期间（约 150ms 后）并发反查：因为延迟发生在事务提交之后，GET 应立刻命中已提交工单
        Thread.sleep(150);
        assertThat(postElapsedFuture.isDone()).isFalse();

        mockMvc.perform(get("/api/tickets/by-request/" + requestId)
                        .header("X-Trace-Id", traceId))
                .andExpect(status().isOk())
                .andExpect(header().string("X-Trace-Id", traceId))
                .andExpect(jsonPath("$.requestId").value(requestId))
                .andExpect(jsonPath("$.traceId").value(traceId));

        long postElapsedMs = postElapsedFuture.get(5, TimeUnit.SECONDS);
        assertThat(postElapsedMs).isGreaterThanOrEqualTo(400L);

        // 幂等重放默认不触发延迟
        long replayStartMs = System.currentTimeMillis();
        mockMvc.perform(post("/api/tickets")
                        .contentType(MediaType.APPLICATION_JSON)
                        .header("X-Trace-Id", traceId)
                        .content(body))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.idempotentReplay").value(true));
        long replayElapsedMs = System.currentTimeMillis() - replayStartMs;
        assertThat(replayElapsedMs).isLessThan(300L);

        String logs = output.getOut();
        int idxCommitted = logs.indexOf("Transaction COMMITTED create_ticket");
        int idxInjectDelay = logs.indexOf("Injecting post-commit response delay 450ms");
        int idxLookupStart = logs.indexOf("Lookup ticket by requestId=" + requestId);
        int idxLookupHit = logs.indexOf("Lookup ticket hit");
        int idxFinishDelay = logs.indexOf("Finished post-commit response delay 450ms");

        assertThat(logs).contains("[java] [traceId=" + traceId + "]");
        assertThat(idxCommitted).isGreaterThanOrEqualTo(0);
        assertThat(idxInjectDelay).isGreaterThan(idxCommitted);
        assertThat(idxLookupStart).isGreaterThan(idxInjectDelay);
        assertThat(idxLookupHit).isGreaterThan(idxLookupStart);
        assertThat(idxFinishDelay).isGreaterThan(idxLookupHit);
    }

    @Test
    void shouldReturnZeroDelayWhenDemoSwitchDisabled() {
        DemoFaultProperties props = new DemoFaultProperties();
        props.setEnabled(false);
        props.setPostCommitDelayMs(5000L);
        assertThat(props.effectivePostCommitDelayMs()).isZero();

        props.setEnabled(true);
        assertThat(props.effectivePostCommitDelayMs()).isEqualTo(5000L);
    }
}
