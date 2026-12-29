CREATE TABLE IF NOT EXISTS refund_approval (
    request_id VARCHAR(128) PRIMARY KEY,
    token_hash CHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    order_id VARCHAR(64) NOT NULL,
    item_id VARCHAR(64) NOT NULL,
    quantity INT NOT NULL,
    reason_code VARCHAR(32) NOT NULL,
    amount BIGINT NOT NULL,
    expires_ms BIGINT NOT NULL,
    used_ms BIGINT NULL
);

CREATE TABLE IF NOT EXISTS refund_cancellation (
    ticket_id VARCHAR(64) PRIMARY KEY,
    operator_id VARCHAR(64) NOT NULL,
    reason VARCHAR(500) NOT NULL,
    amount BIGINT NOT NULL,
    quantity INT NOT NULL,
    failures INT NOT NULL,
    cancelled_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
