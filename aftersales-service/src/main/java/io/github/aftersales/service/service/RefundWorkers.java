package io.github.aftersales.service.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.rabbitmq.client.Channel;
import io.github.aftersales.service.service.RefundOutbox.Job;
import jakarta.annotation.PreDestroy;
import java.io.IOException;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.MessageBuilder;
import org.springframework.amqp.core.MessageDeliveryMode;
import org.springframework.amqp.core.Queue;
import org.springframework.amqp.core.QueueBuilder;
import org.springframework.amqp.rabbit.annotation.RabbitListener;
import org.springframework.amqp.rabbit.connection.CorrelationData;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Bean;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.transaction.event.TransactionalEventListener;

@Component
@ConditionalOnProperty(name = "refund.async.enabled", havingValue = "true")
class RefundWorkers {
    private static final Logger log = LoggerFactory.getLogger(RefundWorkers.class);
    private final RefundOutbox outbox;
    private final TicketService tickets;
    private final RabbitTemplate rabbit;
    private final ObjectMapper json;
    private final String queue;
    private final ThreadPoolExecutor publisher = new ThreadPoolExecutor(
            1, 2, 30, TimeUnit.SECONDS, new ArrayBlockingQueue<>(256),
            (task, pool) -> log.warn("Refund publisher busy, scheduled processing remains active"));

    RefundWorkers(RefundOutbox outbox, TicketService tickets, RabbitTemplate rabbit, ObjectMapper json,
            @Value("${refund.async.queue:aftersales.refund}") String queue,
            @Value("${refund.async.workers:4}") int workers) {
        if (workers < 1 || workers > 32) throw new IllegalArgumentException("workers must be 1..32");
        this.outbox = outbox;
        this.tickets = tickets;
        this.rabbit = rabbit;
        this.json = json;
        this.queue = queue;
    }

    @Bean
    Queue refundQueue() {
        return QueueBuilder.durable(queue).quorum().deadLetterExchange("")
                .deadLetterRoutingKey(queue + ".invalid").build();
    }

    @Bean
    Queue invalidRefundQueue() {
        return QueueBuilder.durable(queue + ".invalid").quorum().build();
    }

    @TransactionalEventListener
    public void afterCommit(Job job) {
        publisher.execute(() -> dispatch(job));
    }

    private void dispatch(Job job) {
        try {
            Message message = MessageBuilder.withBody(json.writeValueAsBytes(job))
                    .setMessageId(job.id() + ":" + job.failures())
                    .setContentType("application/json")
                    .setDeliveryMode(MessageDeliveryMode.PERSISTENT).build();
            CorrelationData receipt = new CorrelationData();
            rabbit.send("", queue, message, receipt);
            receipt.getFuture().orTimeout(4, TimeUnit.SECONDS).thenAcceptAsync(confirm -> {
                if (confirm.isAck() && receipt.getReturned() == null) {
                    outbox.sent(job);
                } else {
                    log.warn("Refund {} was not routed or confirmed", job.id());
                }
            }, publisher).exceptionally(error -> {
                log.warn("Refund {} awaits scheduled processing", job.id(), error);
                return null;
            });
        } catch (IOException | RuntimeException ex) {
            log.warn("Refund {} awaits scheduled processing: {}", job.id(), ex.getMessage());
        }
    }

    @Scheduled(fixedDelay = 500)
    void recover() {
        for (Job job : outbox.due(System.currentTimeMillis())) {
            process(job);
        }
    }

    @RabbitListener(queues = "${refund.async.queue:aftersales.refund}",
            concurrency = "${refund.async.workers:4}", ackMode = "MANUAL")
    public void receive(Message message, Channel channel) throws IOException {
        long tag = message.getMessageProperties().getDeliveryTag();
        Job job;
        try {
            var body = json.readTree(message.getBody());
            if (!body.path("id").isTextual() || body.path("id").asText().isBlank()
                    || !body.path("failures").isInt() || body.path("failures").intValue() < 0) {
                channel.basicReject(tag, false);
                return;
            }
            job = new Job(body.get("id").textValue(), body.get("failures").intValue());
        } catch (com.fasterxml.jackson.core.JsonProcessingException ex) {
            channel.basicReject(tag, false);
            return;
        }
        try {
            process(job);
        } catch (RuntimeException failure) {
            channel.basicNack(tag, false, true);
            throw failure;
        }
        channel.basicAck(tag, false);
    }

    private void process(Job job) {
        try {
            outbox.consume(job, tickets::refundFromOutbox);
        } catch (RuntimeException ex) {
            outbox.failed(job, ex);
            log.error("Refund failed for ticket {} on attempt {}", job.id(), job.failures() + 1, ex);
        }
    }

    @PreDestroy
    void close() {
        publisher.shutdownNow();
    }
}
