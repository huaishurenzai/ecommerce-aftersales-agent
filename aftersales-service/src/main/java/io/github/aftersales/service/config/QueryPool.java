package io.github.aftersales.service.config;

import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;
import org.springframework.context.annotation.*;

@Configuration
public class QueryPool {
    @Bean(destroyMethod="shutdown")
    public ThreadPoolExecutor contextPool() {
        AtomicInteger ids = new AtomicInteger();
        return new ThreadPoolExecutor(8, 24, 30, TimeUnit.SECONDS, new ArrayBlockingQueue<>(128),
                task -> new Thread(task, "aftersales-context-" + ids.incrementAndGet()),
                new ThreadPoolExecutor.AbortPolicy());
    }
}
