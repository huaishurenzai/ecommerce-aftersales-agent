package io.github.aftersales.service.service;

import io.github.aftersales.service.common.ApiException;
import io.github.aftersales.service.dto.CreateTicketRequest;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.Map;
import java.util.UUID;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class RefundApproval {
    public record Consent(String requestId, String orderId, String orderItemId,
                          int quantity, String reasonCode, long amountCents, String sessionId, String checkpointId) {}
    public record Grant(String approval, long expiresMs) {}
    private final redis.clients.jedis.JedisPooled redis;
    private final JdbcTemplate db;
    private final boolean required;
    private final Map<String,String> users;
    private final Map<String,String> operators;

    public RefundApproval(JdbcTemplate db, @Value("${refund.async.redis-uri:redis://127.0.0.1:6379}") java.net.URI uri, @Value("${refund.approval.required:true}") boolean required,
            @Value("${refund.approval.users:}") String buyers,
            @Value("${refund.approval.operators:}") String staff) {
        this.db = db;
        redis = new redis.clients.jedis.JedisPooled(uri);
        this.required = required;
        users = accounts(buyers);
        operators = accounts(staff);
        if (users.keySet().stream().anyMatch(operators::containsKey)) {
            throw new IllegalArgumentException("Approval and operator keys must be distinct");
        }
    }

    private static Map<String,String> accounts(String config) {
        Map<String,String> result = new HashMap<>();
        if (!config.isBlank()) {
            for (String pair : config.split(",")) {
                String[] v = pair.split(":", 2);
                if (v.length != 2 || !v[0].matches("[A-Za-z0-9_-]{1,64}")
                        || !v[1].matches("[A-Za-z0-9_-]{32,128}") || result.put(hash(v[1]), v[0]) != null)
                    throw new IllegalArgumentException("Invalid approval account configuration");
            }
        }
        return Map.copyOf(result);
    }

    private static String hash(String text) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256")
                    .digest(text.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException ex) {
            throw new IllegalStateException(ex);
        }
    }

    private static ApiException denied() {
        return new ApiException(HttpStatus.FORBIDDEN, "APPROVAL_DENIED", "授权无效或已过期", Map.of());
    }

    private static String identity(String auth, Map<String,String> accounts) {
        if (auth == null || !auth.startsWith("Bearer ")) throw denied();
        String id = accounts.get(hash(auth.substring(7)));
        if (id == null) throw denied();
        return id;
    }

    public String operator(String auth) {
        return identity(auth, operators);
    }

    public void requireStaff(String auth) {
        if (required) operator(auth);
    }

    @Transactional(isolation = org.springframework.transaction.annotation.Isolation.READ_COMMITTED)
    public Grant authorize(String auth, Consent c) {
        String user = identity(auth, users);
        if (c.requestId() == null || !c.requestId().matches("[A-Za-z0-9_-]{1,128}")
                || c.reasonCode() == null || !c.reasonCode().matches("[A-Z_]{1,32}")
                || c.quantity() < 1 || c.amountCents() < 1) throw denied();
        var owners = db.queryForList("""
                SELECT o.user_id FROM orders o JOIN order_items i ON i.order_id=o.order_id
                WHERE o.order_id=? AND i.order_item_id=?
                """, String.class, c.orderId(), c.orderItemId());
        if (!owners.equals(java.util.List.of(user))) throw denied();
        long now = System.currentTimeMillis();
        String secret = UUID.randomUUID().toString();
        if (c.sessionId() == null || c.checkpointId() == null) throw stale();
        String tokenHash = digest(user, secret, c);
        long expiry = now + 300000;
        int changed = db.update("""
                UPDATE refund_approval SET token_hash=?, order_id=?, item_id=?, quantity=?,
                    reason_code=?, amount=?, expires_ms=?
                WHERE request_id=? AND user_id=? AND used_ms IS NULL
                """, tokenHash, c.orderId(), c.orderItemId(), c.quantity(), c.reasonCode(),
                c.amountCents(), expiry, c.requestId(), user);
        if (changed == 1) return new Grant(secret, expiry);
        try {
            db.update("""
                    INSERT INTO refund_approval
                    (request_id,token_hash,user_id,order_id,item_id,quantity,reason_code,amount,expires_ms)
                    VALUES (?,?,?,?,?,?,?,?,?)
                    """, c.requestId(), tokenHash, user, c.orderId(), c.orderItemId(),
                    c.quantity(), c.reasonCode(), c.amountCents(), expiry);
        } catch (org.springframework.dao.DuplicateKeyException ex) {
            throw stale();
        }
        return new Grant(secret, expiry);
    }

    private static String digest(String user, String secret, Consent c) {
        return hash(java.util.Arrays.toString(new String[]{hash(user), hash(secret), hash(c.requestId()),
                hash(c.orderId()), hash(c.orderItemId()), hash(c.reasonCode()), hash(c.sessionId()),
                hash(c.checkpointId()), String.valueOf(c.quantity()), String.valueOf(c.amountCents())}));
    }

    private static ApiException stale() {
        return new ApiException(HttpStatus.CONFLICT, "STALE_APPROVAL", "请重新核对退款申请");
    }

    void requireSecret(String secret) {
        if (required && secret == null) throw denied();
    }

    void checkReplay() {
        if (required) throw stale();
    }

    @Transactional(propagation = org.springframework.transaction.annotation.Propagation.MANDATORY)
    public void consume(CreateTicketRequest r, String secret) {
        if (!required) return;
        if (secret == null) throw denied();
        if (r.sessionId()==null || r.checkpointId()==null || r.amountCents()==null) throw stale();
        Consent consent = new Consent(r.requestId(),r.orderId(),r.orderItemId(),r.quantity(),
                r.reasonCode(),r.amountCents(),r.sessionId(),r.checkpointId());
        String current = redis.get("refund:current:" + r.userId() + ":" + r.sessionId());
        if (!r.checkpointId().equals(current)) throw stale();
        long now = System.currentTimeMillis();
        int updated = db.update("""
                UPDATE refund_approval SET used_ms=?
                WHERE request_id=? AND user_id=? AND token_hash=? AND used_ms IS NULL AND expires_ms>?
                """, now, r.requestId(), r.userId(), digest(r.userId(), secret, consent), now);
        if (updated != 1) throw stale();
    }

    @jakarta.annotation.PreDestroy
    void close() { redis.close(); }
}
