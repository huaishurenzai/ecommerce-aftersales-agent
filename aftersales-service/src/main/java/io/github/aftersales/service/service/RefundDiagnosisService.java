package io.github.aftersales.service.service;

import io.github.aftersales.service.common.ApiException;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.FutureTask;
import java.util.concurrent.Semaphore;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.ResultSetExtractor;
import org.springframework.stereotype.Service;

@Service
public class RefundDiagnosisService {
    private record Key(String user, String order) {}
    public record Ticket(String ticketId, String status, long refundAmountCents,
                         String reviewReason, String taskState, int failures) {}
    public record Snapshot(String readId, String userId, String orderId, long paidAmountCents,
                           long refundedAmountCents, long reservedAmountCents, List<Ticket> tickets) {}

    private final JdbcTemplate db;
    private final ConcurrentHashMap<Key, FutureTask<Snapshot>> active = new ConcurrentHashMap<>();
    private final Semaphore permits = new Semaphore(6);

    public RefundDiagnosisService(JdbcTemplate db) {
        this.db = db;
    }

    public Snapshot get(String user, String order) {
        Key key = new Key(user, order);
        FutureTask<Snapshot> task = new FutureTask<>(() -> read(key));
        FutureTask<Snapshot> pending = active.putIfAbsent(key, task);
        if (pending == null) {
            try {
                task.run();
            } finally {
                active.remove(key, task);
            }
        }
        try {
            return (pending == null ? task : pending).get(2, TimeUnit.SECONDS);
        } catch (InterruptedException ex) {
            Thread.currentThread().interrupt();
            throw busy();
        } catch (TimeoutException ex) {
            throw busy();
        } catch (ExecutionException ex) {
            if (ex.getCause() instanceof RuntimeException cause) throw cause;
            throw new IllegalStateException(ex.getCause());
        }
    }

    private static ApiException busy() {
        return new ApiException(HttpStatus.SERVICE_UNAVAILABLE, "DIAGNOSIS_BUSY", "退款查询繁忙，请稍后重试");
    }

    private Snapshot read(Key key) {
        if (!permits.tryAcquire()) throw busy();
        try {
            // One statement keeps balances, ticket transitions and worker outcomes in one read view.
            return db.query("""
                    SELECT o.user_id,o.order_id,o.paid_amount_cents,o.refunded_amount_cents,
                           o.reserved_amount_cents,t.ticket_id,t.status,t.refund_amount_cents,
                           t.review_reason,CASE r.status WHEN 'DEAD' THEN 'FAILED' WHEN 'PENDING' THEN 'READY' WHEN 'SENT' THEN 'READY' ELSE r.status END,r.retry_count
                    FROM orders o LEFT JOIN aftersales_tickets t
                      ON t.order_id=o.order_id AND t.user_id=o.user_id
                    LEFT JOIN refund_outbox r ON r.biz_id=t.ticket_id
                    WHERE o.user_id=? AND o.order_id=?
                    ORDER BY t.created_at DESC,t.ticket_id DESC
                    """, (ResultSetExtractor<Snapshot>) rows -> {
                if (!rows.next() || !key.user().equals(rows.getString(1)) || !key.order().equals(rows.getString(2))) {
                    throw new ApiException(HttpStatus.NOT_FOUND, "ORDER_NOT_FOUND", "请核对订单号");
                }
                long paid = rows.getLong(3), refunded = rows.getLong(4), reserved = rows.getLong(5);
                List<Ticket> tickets = new ArrayList<>();
                do {
                    if (rows.getString(6) != null) {
                        tickets.add(new Ticket(rows.getString(6), rows.getString(7), rows.getLong(8),
                                rows.getString(9), rows.getString(10), rows.getInt(11)));
                    }
                } while (rows.next());
                return new Snapshot(UUID.randomUUID().toString(), key.user(), key.order(), paid,
                        refunded, reserved, List.copyOf(tickets));
            }, key.user(), key.order());
        } finally {
            permits.release();
        }
    }
}
