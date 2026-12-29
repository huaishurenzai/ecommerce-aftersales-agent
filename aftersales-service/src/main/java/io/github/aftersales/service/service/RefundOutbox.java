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

    @org.springframework.beans.factory.annotation.Autowired
    private org.springframework.context.ApplicationEventPublisher events;
    private final JdbcTemplate db;
    private final TransactionTemplate tx;
    private final boolean enabled;

    RefundOutbox(JdbcTemplate db, TransactionTemplate tx,
            @Value("${refund.async.enabled:false}") boolean enabled) {
        this.db = db;
        // 消费者在等待订单锁后需要读取最新的工单与明细。
        this.tx = new TransactionTemplate(tx.getTransactionManager());
        this.tx.setPropagationBehavior(TransactionTemplate.PROPAGATION_REQUIRES_NEW);
        this.tx.setIsolationLevel(TransactionTemplate.ISOLATION_READ_COMMITTED);
        this.enabled = enabled;
    }

    void recordApproval(AftersalesTicketEntity ticket) {
        if (enabled && TicketStatus.APPROVED.name().equals(ticket.getStatus())) {
            String id = ticket.getTicketId();
            db.update("INSERT INTO refund_outbox(biz_id,payload,next_retry_time) VALUES (?,?,?)",
                    id, "{\"ticket\":\"" + id + "\"}", System.currentTimeMillis()+LEASE_MS);
            events.publishEvent(new Job(id, 0));
        }
    }

    private static final long LEASE_MS = 5000;

    List<Job> due(long now) {
        return tx.execute(status -> {
            List<Job> jobs = db.query("""
                SELECT biz_id, retry_count FROM refund_outbox
                WHERE status IN ('PENDING','SENT') AND next_retry_time<=? ORDER BY next_retry_time, biz_id LIMIT 50 FOR UPDATE SKIP LOCKED
                """, (rs, i) -> new Job(rs.getString(1), rs.getInt(2)), now);
            if (!jobs.isEmpty()) {
                db.batchUpdate("UPDATE refund_outbox SET next_retry_time=? WHERE biz_id=?",
                        jobs, 50, (ps, job) -> {
                            ps.setLong(1, now + LEASE_MS);
                            ps.setString(2, job.id());
                        });
            }
            return jobs;
        });
    }

    // 定时任务直接处理到期的数据库记录。
    void sent(Job job) {
        tx.executeWithoutResult(status ->
        db.update("""
                UPDATE refund_outbox SET status='SENT', next_retry_time=?
                WHERE biz_id=? AND status IN ('PENDING','SENT') AND retry_count=?
                """, System.currentTimeMillis()+30000, job.id(), job.failures()));
    }

    void consume(Job job, BiConsumer<String, String> refund) {
        tx.executeWithoutResult(status -> {
            var rows = db.queryForList("""
                    SELECT retry_count FROM refund_outbox
                    WHERE biz_id=? AND status IN ('PENDING','SENT') FOR UPDATE
                    """, Integer.class, job.id());
            if (rows.isEmpty() || rows.get(0) != job.failures()) return;
            String orderId = db.queryForObject("SELECT order_id FROM aftersales_tickets WHERE ticket_id=?",
                    String.class, job.id());
            refund.accept(job.id(), orderId);
            db.update("UPDATE refund_outbox SET status='DONE' WHERE biz_id=?", job.id());
        });
    }

    void failed(Job job, RuntimeException failure) {
        boolean temporary = failure instanceof org.springframework.dao.TransientDataAccessException
                || failure instanceof org.springframework.dao.DataAccessResourceFailureException
                || failure instanceof org.springframework.transaction.CannotCreateTransactionException;
        int count = job.failures() + 1;
        db.update("""
                UPDATE refund_outbox SET retry_count=?, status=?, next_retry_time=?
                WHERE biz_id=? AND status IN ('PENDING','SENT') AND retry_count=?
                """, count, !temporary && count >= 3 ? "DEAD" : "PENDING",
                System.currentTimeMillis() + (1000L << Math.min(8, count - 1)), job.id(), job.failures());
    }
}
