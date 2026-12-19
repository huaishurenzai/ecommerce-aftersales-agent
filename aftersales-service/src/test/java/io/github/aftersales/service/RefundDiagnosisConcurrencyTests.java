package io.github.aftersales.service;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import io.github.aftersales.service.common.ApiException;
import io.github.aftersales.service.service.RefundDiagnosisService;
import io.github.aftersales.service.service.RefundDiagnosisService.Snapshot;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.ResultSetExtractor;

class RefundDiagnosisConcurrencyTests {
    @Test
    void saturatedReadsRejectOtherKeysThenReleasePermits() throws Exception {
        var entered = new CountDownLatch(6);
        var release = new CountDownLatch(1);
        var db = new JdbcTemplate() {
            @Override
            @SuppressWarnings("unchecked")
            public <T> T query(String sql, ResultSetExtractor<T> extractor, Object... args) {
                entered.countDown();
                try {
                    if (!release.await(8, TimeUnit.SECONDS)) throw new AssertionError("release timed out");
                } catch (InterruptedException e) {
                    throw new AssertionError(e);
                }
                return (T) new Snapshot("read", (String) args[0], (String) args[1], 100, 0, 0, List.of());
            }
        };
        var service = new RefundDiagnosisService(db);
        var pool = Executors.newFixedThreadPool(6);
        try {
            for (int i = 0; i < 6; i++) {
                String order = "order-" + i;
                pool.submit(() -> service.get("user-A", order));
            }
            assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();
            assertThatThrownBy(() -> service.get("user-B", "order-0"))
                    .isInstanceOfSatisfying(ApiException.class,
                            ex -> assertThat(ex.getStatus().value()).isEqualTo(503));
        } finally {
            release.countDown();
            pool.shutdown();
            assertThat(pool.awaitTermination(5, TimeUnit.SECONDS)).isTrue();
        }
        assertThat(service.get("user-B", "order-0").userId()).isEqualTo("user-B");
    }
}
