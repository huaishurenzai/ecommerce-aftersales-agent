-- 第 18 天：标准初始化建表脚本（兼容 Docker /docker-entrypoint-initdb.d 与本机 MySQL 8）

CREATE TABLE IF NOT EXISTS demo_record (
    id BIGINT NOT NULL PRIMARY KEY,
    message VARCHAR(100) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS orders (
    order_id VARCHAR(64) NOT NULL PRIMARY KEY,
    user_id VARCHAR(64) NOT NULL,
    status VARCHAR(32) NOT NULL,
    delivered_at DATETIME NULL,
    paid_amount_cents BIGINT NOT NULL,
    refunded_amount_cents BIGINT NOT NULL DEFAULT 0,
    reserved_amount_cents BIGINT NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_orders_user_id (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS order_items (
    order_item_id VARCHAR(64) NOT NULL PRIMARY KEY,
    order_id VARCHAR(64) NOT NULL,
    sku_id VARCHAR(64) NOT NULL,
    product_name VARCHAR(200) NOT NULL,
    unit_price_cents BIGINT NOT NULL,
    quantity INT NOT NULL,
    refunded_quantity INT NOT NULL DEFAULT 0,
    reserved_quantity INT NOT NULL DEFAULT 0,
    paid_amount_cents BIGINT NOT NULL,
    refunded_amount_cents BIGINT NOT NULL DEFAULT 0,
    reserved_amount_cents BIGINT NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_order_items_order_id (order_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS aftersales_tickets (
    ticket_id VARCHAR(64) NOT NULL PRIMARY KEY,
    request_id VARCHAR(128) NOT NULL,
    request_hash VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    order_id VARCHAR(64) NOT NULL,
    order_item_id VARCHAR(64) NOT NULL,
    quantity INT NOT NULL,
    refund_amount_cents BIGINT NOT NULL,
    reason_code VARCHAR(32) NOT NULL,
    reason_detail VARCHAR(500) NULL,
    status VARCHAR(32) NOT NULL,
    version INT NOT NULL DEFAULT 0,
    review_required TINYINT(1) NOT NULL DEFAULT 0,
    review_reason VARCHAR(200) NULL,
    reviewer VARCHAR(64) NULL,
    review_comment VARCHAR(500) NULL,
    reviewed_at DATETIME NULL,
    refunded_at DATETIME NULL,
    trace_id VARCHAR(128) NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_tickets_request_id (request_id),
    INDEX idx_ticket_history (order_id, created_at, ticket_id),
    INDEX idx_tickets_user_id (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS refund_outbox (
    ticket_id VARCHAR(64) PRIMARY KEY,
    state VARCHAR(16) NOT NULL DEFAULT 'READY',
    failures INT NOT NULL DEFAULT 0,
    next_send_ms BIGINT NOT NULL DEFAULT 0,
    INDEX idx_refund_due (state, next_send_ms)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
