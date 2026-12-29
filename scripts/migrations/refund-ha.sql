ALTER TABLE order_items ADD COLUMN version INT NOT NULL DEFAULT 0;
ALTER TABLE refund_outbox
  DROP INDEX idx_refund_due, DROP PRIMARY KEY,
  CHANGE ticket_id biz_id VARCHAR(64) NOT NULL UNIQUE,
  ADD id BIGINT AUTO_INCREMENT PRIMARY KEY,
  ADD payload VARCHAR(512),
  CHANGE state status VARCHAR(16) NOT NULL DEFAULT 'PENDING',
  CHANGE failures retry_count INT NOT NULL DEFAULT 0,
  CHANGE next_send_ms next_retry_time BIGINT NOT NULL DEFAULT 0,
  ADD created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  ADD updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  ADD INDEX idx_refund_due(status,next_retry_time,biz_id);
UPDATE refund_outbox SET payload=JSON_OBJECT('ticket',biz_id),
 status=CASE status WHEN 'READY' THEN 'PENDING' WHEN 'FAILED' THEN 'DEAD' ELSE status END;
ALTER TABLE refund_outbox MODIFY payload VARCHAR(512) NOT NULL;
ALTER TABLE aftersales_tickets DROP INDEX idx_tickets_user_id, ADD INDEX idx_ticket_recent(user_id,status,created_at DESC,ticket_id DESC);
ALTER TABLE order_items DROP INDEX idx_order_items_order_id, ADD INDEX idx_item_order(order_id,order_item_id,sku_id);

CREATE TABLE IF NOT EXISTS refund_rule (
    id INT PRIMARY KEY,
    window_days INT NOT NULL,
    auto_cents BIGINT NOT NULL,
    auto_days INT NOT NULL
);
