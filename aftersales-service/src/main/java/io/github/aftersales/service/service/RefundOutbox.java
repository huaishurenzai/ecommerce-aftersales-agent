package io.github.aftersales.service.service;

import io.github.aftersales.service.domain.entity.AftersalesTicketEntity;
import io.github.aftersales.service.domain.enums.TicketStatus;
import java.util.List;
import java.util.function.BiConsumer;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;
import org.springframework.transaction.support.TransactionTemplate;

@Component
class RefundOutbox {
    record Job(String id, int failures) {}

    private final JdbcTemplate db;
    private final TransactionTemplate tx;
    private final boolean enabled;

    RefundOutbox(JdbcTemplate db, TransactionTemplate tx,
            @Value("${refund.async.enabled:false}") boolean enabled) {
        this.db = db;
        // 消费者在等待订单锁后需要读取最新的工单与明细。
        this.tx = new TransactionTemplate(tx.getTransactionManager());
        this.tx.setIsolationLevel(TransactionTemplate.ISOLATION_READ_COMMITTED);
        this.enabled = enabled;
    }

    void recordApproval(AftersalesTicketEntity ticket) {
        if (enabled && TicketStatus.APPROVED.name().equals(ticket.getStatus())) {
            db.update("INSERT INTO refund_outbox(ticket_id) VALUES (?)", ticket.getTicketId());
        }
    }

    private static final long LEASE_MS = 5000;

    List<Job> due(long now) {
        return tx.execute(status -> {
            List<Job> jobs = db.query("""
                SELECT ticket_id, failures FROM refund_outbox
                WHERE state='READY' AND next_send_ms<=? ORDER BY next_send_ms, ticket_id LIMIT 50 FOR UPDATE SKIP LOCKED
                """, (rs, i) -> new Job(rs.getString(1), rs.getInt(2)), now);
            if (!jobs.isEmpty()) {
                db.batchUpdate("UPDATE refund_outbox SET next_send_ms=? WHERE ticket_id=?",
                        jobs, 50, (ps, job) -> {
                            ps.setLong(1, now + LEASE_MS);
                            ps.setString(2, job.id());
                        });
            }
            return jobs;
        });
    }

    // Redis 丢失消息时，尚未完成的任务到期后重新投递。
    void sent(Job job, long now) {
        db.update("""
                UPDATE refund_outbox SET next_send_ms=?
                WHERE ticket_id=? AND state='READY' AND failures=? AND next_send_ms=?
                """, now + 60000, job.id(), job.failures(), now + LEASE_MS);
    }

    void consume(Job job, BiConsumer<String, String> refund) {
        tx.executeWithoutResult(status -> {
            var rows = db.queryForList("""
                    SELECT failures FROM refund_outbox
                    WHERE ticket_id=? AND state='READY' FOR UPDATE
                    """, Integer.class, job.id());
            if (rows.isEmpty() || rows.get(0) != job.failures()) return;
            String orderId = db.queryForObject("SELECT order_id FROM aftersales_tickets WHERE ticket_id=?",
                    String.class, job.id());
            refund.accept(job.id(), orderId);
            db.update("UPDATE refund_outbox SET state='DONE' WHERE ticket_id=?", job.id());
        });
    }

    void failed(Job job) {
        int count = job.failures() + 1;
        db.update("""
                UPDATE refund_outbox SET failures=?, state=?, next_send_ms=?
                WHERE ticket_id=? AND state='READY' AND failures=?
                """, count, count >= 3 ? "FAILED" : "READY",
                System.currentTimeMillis() + 1000L * count, job.id(), job.failures());
    }
}
