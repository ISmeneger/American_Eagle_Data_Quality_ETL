-- Read-only checks for data/samples/valid on PostgreSQL 16.
-- Run each statement separately in DBeaver, or run the file with psql.
-- For a different copy of this sample replace the UUID throughout the file.
-- PASSED / FAILED are result values, not psql exit codes.

-- 1. One run_id per attempt. Inspect status and errors in chronological order.
SELECT batch_id, run_id, started_at, finished_at - started_at AS duration,
       status, error_message
FROM audit.etl_runs
WHERE batch_id = 'c28e3e91-5744-4083-9668-76825ec9f201'
ORDER BY started_at, run_id;

-- 2. Six entities, 24 source records. Check numbering as well as counts.
WITH sample AS (
    SELECT 'c28e3e91-5744-4083-9668-76825ec9f201'::uuid AS batch_id
), expected(entity, n) AS (
    VALUES ('customers', 3), ('categories', 3), ('products', 5),
           ('inventory', 6), ('orders', 3), ('order_items', 4)
), records AS (
    SELECT 'customers' AS entity, record_number FROM raw.customers JOIN sample USING (batch_id)
    UNION ALL
    SELECT 'categories', record_number FROM raw.categories JOIN sample USING (batch_id)
    UNION ALL
    SELECT 'products', record_number FROM raw.products JOIN sample USING (batch_id)
    UNION ALL
    SELECT 'inventory', record_number FROM raw.inventory JOIN sample USING (batch_id)
    UNION ALL
    SELECT 'orders', record_number FROM raw.orders JOIN sample USING (batch_id)
    UNION ALL
    SELECT 'order_items', record_number FROM raw.order_items JOIN sample USING (batch_id)
)
SELECT entity, n AS expected_rows, count(record_number) AS actual_rows,
       CASE WHEN count(record_number) = n AND count(DISTINCT record_number) = n
                 AND min(record_number) = 1 AND max(record_number) = n
            THEN 'PASSED' ELSE 'FAILED' END AS result
FROM expected LEFT JOIN records USING (entity)
GROUP BY entity, n
ORDER BY entity;

-- 3. Inspect original CSV fields, including false and zero stock.
SELECT record_number, product_id, category_id, name, price, is_active, loaded_at
FROM raw.products
WHERE batch_id = 'c28e3e91-5744-4083-9668-76825ec9f201'
ORDER BY record_number;

SELECT record_number, sku, product_id, size, stock_quantity
FROM raw.inventory
WHERE batch_id = 'c28e3e91-5744-4083-9668-76825ec9f201'
ORDER BY record_number;

-- 4. Inspect the original JSON fields before reconciliation.
SELECT record_number, payload ->> 'order_id' AS order_id,
       payload ->> 'customer_id' AS customer_id, payload ->> 'status' AS status,
       payload ->> 'created_at' AS created_at, payload ->> 'declared_total' AS declared_total
FROM raw.orders
WHERE batch_id = 'c28e3e91-5744-4083-9668-76825ec9f201'
ORDER BY record_number;

-- 5. DQ-008 plus sample expectations. Keep missing orders and orphan items visible.
-- Only cast bounded decimal strings. Never let SUM silently skip an invalid line.
WITH sample AS (
    SELECT 'c28e3e91-5744-4083-9668-76825ec9f201'::uuid AS batch_id
), expected(order_id, expected_status, amount, lines) AS (
    VALUES ('1001', 'paid', 99.85, 2), ('1002', 'placed', 69.95, 1),
           ('1003', 'cancelled', 74.95, 1)
), headers AS (
    SELECT payload ->> 'order_id' AS order_id, payload ->> 'status' AS status,
           CASE WHEN payload ->> 'declared_total' ~ '^[0-9]{1,12}[.][0-9]{2}$'
                THEN (payload ->> 'declared_total')::numeric END AS declared_total,
           count(*) OVER (PARTITION BY payload ->> 'order_id') AS copies
    FROM raw.orders JOIN sample USING (batch_id)
), items AS (
    SELECT payload ->> 'order_id' AS order_id, payload ->> 'sku' AS sku,
           CASE WHEN payload ->> 'quantity' ~ '^[1-9][0-9]{0,9}$'
                     AND payload ->> 'unit_price' ~ '^[0-9]{1,8}[.][0-9]{2}$'
                THEN (payload ->> 'quantity')::numeric
                   * (payload ->> 'unit_price')::numeric END AS line_amount
    FROM raw.order_items JOIN sample USING (batch_id)
), totals AS (
    SELECT order_id, count(*) AS item_count,
           CASE WHEN count(line_amount) = count(*) AND count(DISTINCT sku) = count(*)
                THEN sum(line_amount) END AS calculated_total
    FROM items GROUP BY order_id
), comparison AS (
    SELECT order_id, status, item_count, declared_total, calculated_total,
           declared_total - calculated_total AS difference,
           CASE WHEN copies = 1 AND status = expected_status AND item_count = lines
                     AND declared_total = calculated_total AND declared_total = amount
                THEN 'PASSED' ELSE 'FAILED' END AS result
    FROM expected FULL JOIN headers USING (order_id) FULL JOIN totals USING (order_id)
)
SELECT c.*,
       sum(calculated_total) OVER () AS total_amount,
       sum(calculated_total) FILTER (WHERE status = 'paid') OVER () AS revenue
FROM comparison AS c
ORDER BY c.order_id;

-- 6. Independent header totals. Compare with step 5 only if all rows passed.
WITH orders AS (
    SELECT payload ->> 'status' AS status,
           CASE WHEN payload ->> 'declared_total' ~ '^[0-9]{1,12}[.][0-9]{2}$'
                THEN (payload ->> 'declared_total')::numeric END AS amount
    FROM raw.orders
    WHERE batch_id = 'c28e3e91-5744-4083-9668-76825ec9f201'
), summary AS (
    SELECT count(*) AS total_orders, count(amount) AS valid_amounts,
           count(*) FILTER (WHERE status = 'paid') AS paid_orders,
           sum(amount) AS total_amount, sum(amount) FILTER (WHERE status = 'paid') AS revenue
    FROM orders
)
SELECT total_orders, paid_orders, total_amount, revenue,
       CASE WHEN total_orders = 3 AND valid_amounts = 3 AND paid_orders = 1
                 AND total_amount = 244.75 AND revenue = 99.85
            THEN 'PASSED' ELSE 'FAILED' END AS result
FROM summary;
