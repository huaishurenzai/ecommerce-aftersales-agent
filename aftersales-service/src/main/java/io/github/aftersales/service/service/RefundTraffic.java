package io.github.aftersales.service.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.benmanes.caffeine.cache.Cache;
import com.github.benmanes.caffeine.cache.Caffeine;
import io.github.aftersales.service.common.ApiException;
import jakarta.annotation.PreDestroy;
import java.net.URI;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.function.Supplier;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Component;
import redis.clients.jedis.JedisPooled;
import redis.clients.jedis.exceptions.JedisException;

@Component
public class RefundTraffic {
    private static final String WINDOW = """
            redis.replicate_commands()
            local t=redis.call('TIME')
            local now=t[1]*1000+math.floor(t[2]/1000)
            redis.call('ZREMRANGEBYSCORE',KEYS[1],'-inf',now-60000)
            if redis.call('ZSCORE',KEYS[1],ARGV[1]) then return 1 end
            if redis.call('ZCARD',KEYS[1])>=tonumber(ARGV[2]) then return 0 end
            redis.call('ZADD',KEYS[1],now,ARGV[1])
            redis.call('PEXPIRE',KEYS[1],60000)
            return 1
            """;
    private final Cache<String, Map<String,String>> local = Caffeine.newBuilder()
            .maximumSize(2048).expireAfterWrite(Duration.ofSeconds(30)).build();
    private final ObjectMapper json = new ObjectMapper();
    private final JedisPooled redis;
    private final int limit;

    public RefundTraffic(@Value("${refund.traffic.enabled:false}") boolean enabled,
            @Value("${refund.async.redis-uri:redis://127.0.0.1:6379}") URI uri,
            @Value("${refund.traffic.limit:30}") int limit) {
        this.redis = enabled ? new JedisPooled(uri) : null;
        this.limit = limit;
    }

    void admit(String user, String request) {
        if (redis == null) return;
        try {
            Object allowed = redis.eval(WINDOW, List.of("refund:rate:" + user),
                    List.of(request, String.valueOf(limit)));
            if (Long.valueOf(0).equals(allowed)) {
                throw new ApiException(HttpStatus.TOO_MANY_REQUESTS, "RATE_LIMITED",
                        "申请过于频繁，请稍后重试", Map.of());
            }
        } catch (JedisException e) {
            throw new ApiException(HttpStatus.SERVICE_UNAVAILABLE, "RATE_UNAVAILABLE",
                    "暂时无法受理新申请，请稍后重试", Map.of());
        }
    }

    Map<String,String> names(String user, String order, Supplier<Map<String,String>> load) {
        if (redis == null) return load.get();
        String key = "refund:names:" + user.length() + ":" + user + ":" + order;
        return local.get(key, k -> {
            try {
                String value = redis.get(k);
                if (value != null) return Map.copyOf(json.readValue(value, new TypeReference<Map<String,String>>() {}));
            } catch (JedisException | java.io.IOException | NullPointerException e) {
                return load.get();
            }
            Map<String,String> names = Map.copyOf(load.get());
            try {
                redis.setex(k, 300, json.writeValueAsString(names));
            } catch (JedisException | java.io.IOException ignored) {
                // 商品名称已从数据库读取。
            }
            return names;
        });
    }

    @PreDestroy
    void close() {
        if (redis != null) redis.close();
    }
}
