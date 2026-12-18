package io.github.aftersales.service.service;

import io.github.aftersales.service.service.RefundOutbox.Job;
import jakarta.annotation.PreDestroy;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.boot.context.event.ApplicationReadyEvent;
import org.springframework.context.event.EventListener;
import org.springframework.stereotype.Component;
import redis.clients.jedis.JedisPooled;
import redis.clients.jedis.StreamEntryID;
import redis.clients.jedis.exceptions.JedisDataException;
import redis.clients.jedis.params.XClaimParams;
import redis.clients.jedis.params.XPendingParams;
import redis.clients.jedis.params.XReadGroupParams;
import redis.clients.jedis.resps.StreamEntry;

@Component
@ConditionalOnProperty(name = "refund.async.enabled", havingValue = "true")
class RefundWorkers {
    private static final Logger log = LoggerFactory.getLogger(RefundWorkers.class);
    static final String GROUP = "refund-workers";
    private final RefundOutbox outbox;
    private final TicketService tickets;
    private final JedisPooled redis;
    private final String stream;
    private final int workers;
    private final ScheduledExecutorService pool;
    private volatile boolean ready;

    RefundWorkers(RefundOutbox outbox, TicketService tickets,
            @Value("${refund.async.redis-uri:redis://127.0.0.1:6379}") java.net.URI uri,
            @Value("${refund.async.stream:aftersales:refund}") String stream,
            @Value("${refund.async.workers:4}") int workers) {
        if (workers < 1 || workers > 32) throw new IllegalArgumentException("workers must be 1..32");
        this.outbox = outbox;
        this.tickets = tickets;
        this.stream = stream;
        this.workers = workers;
        this.redis = new JedisPooled(uri);
        this.pool = Executors.newScheduledThreadPool(workers + 1);
    }

    @EventListener(ApplicationReadyEvent.class)
    void start() {
        schedule(this::publish, 500);
        for (int i = 0; i < workers; i++) {
            String consumer = UUID.randomUUID().toString();
            schedule(() -> poll(consumer), 200);
        }
    }

    private void schedule(Runnable task, int delay) {
        pool.scheduleWithFixedDelay(() -> {
            try {
                task.run();
            } catch (RuntimeException ex) {
                log.warn("Refund task will retry: {}", ex.toString());
            }
        }, 0, delay, TimeUnit.MILLISECONDS);
    }

    void publish() {
        if (!ready) {
            try {
                redis.xgroupCreate(stream, GROUP, new StreamEntryID("0-0"), true);
            } catch (JedisDataException ex) {
                if (!ex.getMessage().startsWith("BUSYGROUP")) throw ex;
            }
            ready = true;
        }
        long now = System.currentTimeMillis();
        for (Job job : outbox.due(now)) {
            redis.xadd(stream, StreamEntryID.NEW_ENTRY,
                    Map.of("ticket", job.id(), "attempt", Integer.toString(job.failures())));
            outbox.sent(job, now);
        }
        for (var pending : redis.xpending(stream, GROUP, new XPendingParams("-", "+", 50))) {
            if (pending.getIdleTime() < 10000) continue;
            for (var entry : redis.xclaim(stream, GROUP, "recovery", 10000,
                    new XClaimParams(), pending.getID())) {
                handle(entry);
            }
        }
    }

    void poll(String consumer) {
        if (!ready) return;
        try {
            var batches = redis.xreadGroup(GROUP, consumer, new XReadGroupParams().count(8),
                    Map.of(stream, StreamEntryID.UNRECEIVED_ENTRY));
            if (batches != null) {
                for (var batch : batches) batch.getValue().forEach(this::handle);
            }
        } catch (JedisDataException ex) {
            if (ex.getMessage().startsWith("NOGROUP")) ready = false;
            throw ex;
        }
    }

    private void handle(StreamEntry entry) {
        var fields = entry.getFields();
        Job job = new Job(fields.get("ticket"), Integer.parseInt(fields.get("attempt")));
        try {
            outbox.consume(job, tickets::refundFromOutbox);
        } catch (RuntimeException ex) {
            outbox.failed(job);
            log.error("Refund failed for ticket {} on attempt {}", job.id(), job.failures() + 1, ex);
        }
        redis.xack(stream, GROUP, entry.getID());
        redis.xdel(stream, entry.getID());
    }

    @PreDestroy
    void close() throws InterruptedException {
        pool.shutdownNow();
        try {
            pool.awaitTermination(5, TimeUnit.SECONDS);
        } finally {
            redis.close();
        }
    }
}
