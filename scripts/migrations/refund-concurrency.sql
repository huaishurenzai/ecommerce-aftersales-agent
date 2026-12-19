ALTER TABLE aftersales_tickets
    ADD COLUMN version INT NOT NULL DEFAULT 0,
    ADD INDEX idx_ticket_history (order_id, created_at, ticket_id),
    DROP INDEX idx_tickets_order_id;
