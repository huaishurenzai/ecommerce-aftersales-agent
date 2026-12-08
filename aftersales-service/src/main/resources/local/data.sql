INSERT INTO demo_record (id, message)
VALUES (1, 'MySQL connection verified')
ON DUPLICATE KEY UPDATE id = 1;
