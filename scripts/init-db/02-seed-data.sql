-- 第 18 天：模拟数据初始化脚本（使用相对签收时间，避免日期推进导致 7 天/15 天窗口漂移）

INSERT INTO demo_record (id, message)
VALUES (1, 'MySQL connection verified')
ON DUPLICATE KEY UPDATE message = VALUES(message);

INSERT INTO orders (
    order_id, user_id, status, delivered_at,
    paid_amount_cents, refunded_amount_cents, reserved_amount_cents
) VALUES
    ('ORD-20261201-001', 'U-1001', 'DELIVERED', NOW() - INTERVAL 2 DAY, 21500, 0, 0),
    ('ORD-20261202-002', 'U-1001', 'DELIVERED', NOW() - INTERVAL 4 DAY, 19000, 11000, 0),
    ('ORD-20261203-003', 'U-1001', 'DELIVERED', NOW() - INTERVAL 1 DAY, 22000, 0, 0),
    ('ORD-20261204-004', 'U-2002', 'DELIVERED', NOW() - INTERVAL 2 DAY, 12900, 0, 0)
ON DUPLICATE KEY UPDATE
    delivered_at = VALUES(delivered_at);

INSERT INTO order_items (
    order_item_id, order_id, sku_id, product_name, unit_price_cents,
    quantity, refunded_quantity, reserved_quantity,
    paid_amount_cents, refunded_amount_cents, reserved_amount_cents
) VALUES
    ('ITEM-001-A', 'ORD-20261201-001', 'SKU-CUP-01', '保温杯（白色 500ml）', 6000, 2, 0, 0, 12000, 0, 0),
    ('ITEM-001-B', 'ORD-20261201-001', 'SKU-CUP-02', '保温杯（黑色 500ml）', 6500, 1, 0, 0, 6500, 0, 0),
    ('ITEM-001-C', 'ORD-20261201-001', 'SKU-BRUSH-01', '杯刷', 1500, 2, 0, 0, 3000, 0, 0),
    ('ITEM-002-A', 'ORD-20261202-002', 'SKU-TEE-01', '纯棉 T 恤（L 码）', 8000, 2, 1, 0, 16000, 8000, 0),
    ('ITEM-002-B', 'ORD-20261202-002', 'SKU-SOCK-01', '运动袜（3 双装）', 3000, 1, 1, 0, 3000, 3000, 0),
    ('ITEM-003-A', 'ORD-20261203-003', 'SKU-HEADSET-01', '无线降噪耳机（星耀黑）', 18000, 1, 0, 0, 18000, 0, 0),
    ('ITEM-003-B', 'ORD-20261203-003', 'SKU-CASE-01', '耳机硅胶保护套', 4000, 1, 0, 0, 4000, 0, 0),
    ('ITEM-004-A', 'ORD-20261204-004', 'SKU-MOUSE-01', '无线静音鼠标', 12900, 1, 0, 0, 12900, 0, 0)
ON DUPLICATE KEY UPDATE
    product_name = VALUES(product_name);

INSERT INTO aftersales_tickets (
    ticket_id, request_id, request_hash, user_id, order_id, order_item_id,
    quantity, refund_amount_cents, reason_code, reason_detail, status,
    review_required, review_reason, trace_id, created_at, refunded_at
) VALUES
    (
        'TKT-20261205-0001', 'req-hist-0001',
        'seed-hash-hist-0001', 'U-1001', 'ORD-20261202-002', 'ITEM-002-A',
        1, 8000, 'DISLIKED', '历史退款：尺码偏大退 1 件', 'REFUNDED',
        0, NULL, 'trc-seed-0001', NOW() - INTERVAL 3 DAY, NOW() - INTERVAL 3 DAY
    ),
    (
        'TKT-20261206-0002', 'req-hist-0002',
        'seed-hash-hist-0002', 'U-1001', 'ORD-20261202-002', 'ITEM-002-B',
        1, 3000, 'WRONG_ITEM', '历史退款：寄错颜色退 1 件', 'REFUNDED',
        0, NULL, 'trc-seed-0002', NOW() - INTERVAL 2 DAY, NOW() - INTERVAL 2 DAY
    )
ON DUPLICATE KEY UPDATE
    ticket_id = VALUES(ticket_id);
