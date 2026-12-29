package io.github.aftersales.service.service;

import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.rabbitmq.client.Channel;
import io.github.aftersales.service.service.RefundOutbox.Job;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.ReturnedMessage;
import org.springframework.amqp.rabbit.connection.CorrelationData;
import org.springframework.amqp.rabbit.core.RabbitTemplate;

class RefundWorkersTests {
    private final RabbitTemplate rabbit = mock(RabbitTemplate.class);
    private final RefundOutbox outbox = mock(RefundOutbox.class);
    private final ObjectMapper json = new ObjectMapper();
    private final RefundWorkers workers = new RefundWorkers(outbox, mock(TicketService.class),
            rabbit, json, "test.refund", 1);

    @AfterEach
    void close() {
        workers.close();
    }

    @Test
    void onlyRoutedAndConfirmedMessagesAdvanceTheOutbox() throws Exception {
        var receipts = new LinkedBlockingQueue<CorrelationData>();
        doAnswer(invocation -> {
            receipts.add(invocation.getArgument(3));
            return null;
        }).when(rabbit).send(eq(""), eq("test.refund"), any(Message.class), any(CorrelationData.class));
        for (String id : new String[]{"returned", "nack", "delivered"}) {
            workers.afterCommit(new Job(id, 0));
            var receipt = receipts.poll(5, TimeUnit.SECONDS);
            if ("returned".equals(id)) {
                receipt.setReturned(new ReturnedMessage(new Message(new byte[0]), 312,
                        "NO_ROUTE", "", "test.refund"));
            }
            receipt.getFuture().complete(new CorrelationData.Confirm(!"nack".equals(id), null));
        }
        verify(outbox, timeout(5000)).sent(new Job("delivered", 0));
        verifyNoMoreInteractions(outbox);
    }

    @Test
    void failedRetryPersistenceRequeuesWithoutAcknowledgement() throws Exception {
        var channel = mock(Channel.class);
        var job = new Job("ticket", 0);
        var message = new Message(json.writeValueAsBytes(job));
        message.getMessageProperties().setDeliveryTag(42L);
        doThrow(new IllegalStateException()).when(outbox).consume(eq(job), any());
        doThrow(new IllegalStateException()).when(outbox).failed(eq(job), any());
        org.junit.jupiter.api.Assertions.assertThrows(IllegalStateException.class,
                () -> workers.receive(message, channel));
        verify(channel).basicNack(42L, false, true);
        verifyNoMoreInteractions(channel);
    }
}
