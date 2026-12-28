-- PostgreSQL 16. Read-only check for the TC-01 and TC-14 sample deliveries.
-- Replace the zero UUID once with run_id from the CORE command, then run the whole query.
-- CORE has global keys. This compares current data with one run's accepted records.
WITH requested AS (
    SELECT '00000000-0000-0000-0000-000000000000'::uuid AS run_id
), attempt AS (
    SELECT q.run_id, e.batch_id, e.status
    FROM requested q LEFT JOIN audit.etl_runs e USING (run_id)
), files(source_file) AS (
    VALUES ('customers.csv'), ('categories.csv'), ('products.csv'),
           ('inventory.csv'), ('orders.json'), ('order_items.json')
), src AS (
    SELECT r.source_file, r.record_number, to_jsonb(r) AS v
    FROM raw.customers r JOIN attempt USING (batch_id)
    UNION ALL
    SELECT r.source_file, r.record_number, to_jsonb(r)
    FROM raw.categories r JOIN attempt USING (batch_id)
    UNION ALL
    SELECT r.source_file, r.record_number, to_jsonb(r)
    FROM raw.products r JOIN attempt USING (batch_id)
    UNION ALL
    SELECT r.source_file, r.record_number, to_jsonb(r)
    FROM raw.inventory r JOIN attempt USING (batch_id)
    UNION ALL
    SELECT r.source_file, r.record_number, r.payload::jsonb
    FROM raw.orders r JOIN attempt USING (batch_id)
    UNION ALL
    SELECT r.source_file, r.record_number, r.payload::jsonb
    FROM raw.order_items r JOIN attempt USING (batch_id)
), classified AS (
    SELECT s.*, coalesce(d.reason_count, 0) AS reasons
    FROM src s CROSS JOIN attempt a
    LEFT JOIN audit.rejected_records d
      ON d.run_id = a.run_id AND d.source_file = s.source_file
     AND d.record_number = s.record_number
), accepted AS MATERIALIZED (
    SELECT source_file, v FROM classified WHERE reasons = 0
), expected AS (
    SELECT source_file, CASE source_file
        WHEN 'customers.csv' THEN jsonb_build_object(
            'customer_id', (v->>'customer_id')::int, 'email', lower(trim(v->>'email')))
        WHEN 'categories.csv' THEN jsonb_build_object(
            'category_id', (v->>'category_id')::int, 'name', trim(v->>'name'))
        WHEN 'products.csv' THEN jsonb_build_object(
            'product_id', trim(v->>'product_id'), 'category_id', (v->>'category_id')::int,
            'name', trim(v->>'name'), 'price', (v->>'price')::numeric,
            'is_active', (v->>'is_active')::boolean)
        WHEN 'inventory.csv' THEN jsonb_build_object(
            'sku', trim(v->>'sku'), 'product_id', trim(v->>'product_id'),
            'size', trim(v->>'size'), 'stock_quantity', (v->>'stock_quantity')::int)
        WHEN 'orders.json' THEN jsonb_build_object(
            'order_id', (v->>'order_id')::int, 'customer_id', (v->>'customer_id')::int,
            'status', trim(v->>'status'), 'created_at', (v->>'created_at')::timestamptz)
        WHEN 'order_items.json' THEN jsonb_build_object(
            'order_id', (v->>'order_id')::int, 'sku', trim(v->>'sku'),
            'quantity', (v->>'quantity')::int, 'unit_price', (v->>'unit_price')::numeric)
    END AS data FROM accepted
), headers AS (
    SELECT (v->>'order_id')::int AS order_id, (v->>'declared_total')::numeric AS declared
    FROM accepted WHERE source_file = 'orders.json'
), actual AS (
    SELECT 'customers.csv' AS source_file, to_jsonb(c) AS data FROM core.customers c
    WHERE customer_id IN (SELECT (data->>'customer_id')::int FROM expected WHERE source_file='customers.csv')
    UNION ALL
    SELECT 'categories.csv', to_jsonb(c) FROM core.categories c
    WHERE category_id IN (SELECT (data->>'category_id')::int FROM expected WHERE source_file='categories.csv')
    UNION ALL
    SELECT 'products.csv', to_jsonb(p) FROM core.products p
    WHERE product_id IN (SELECT data->>'product_id' FROM expected WHERE source_file='products.csv')
    UNION ALL
    SELECT 'inventory.csv', to_jsonb(i) FROM core.inventory i
    WHERE sku IN (SELECT data->>'sku' FROM expected WHERE source_file='inventory.csv')
    UNION ALL
    SELECT 'orders.json', to_jsonb(o) FROM core.orders o JOIN headers USING (order_id)
    UNION ALL
    SELECT 'order_items.json', to_jsonb(i) FROM core.order_items i JOIN headers USING (order_id)
), differences AS (
    (SELECT * FROM expected EXCEPT ALL SELECT * FROM actual)
    UNION ALL
    (SELECT * FROM actual EXCEPT ALL SELECT * FROM expected)
), orders AS (
    SELECT h.order_id, h.declared, o.status, sum(i.quantity * i.unit_price) AS amount
    FROM headers h LEFT JOIN core.orders o USING (order_id)
    LEFT JOIN core.order_items i USING (order_id)
    GROUP BY h.order_id, h.declared, o.status
), totals AS (
    SELECT count(*) AS orders_checked,
           count(*) FILTER (WHERE declared IS DISTINCT FROM amount) AS bad_totals,
           coalesce(sum(amount), 0.00) AS total_amount,
           coalesce(sum(amount) FILTER (WHERE status='paid'), 0.00) AS revenue
    FROM orders
), counts AS (
    SELECT f.source_file, count(c.record_number) AS raw_rows,
           count(*) FILTER (WHERE c.reasons=0) AS accepted_rows,
           count(*) FILTER (WHERE c.reasons>0) AS rejected_rows,
           coalesce(sum(c.reasons),0) AS reasons,
           (SELECT count(*) FROM actual x WHERE x.source_file=f.source_file) AS core_rows,
           (SELECT count(*) FROM differences x WHERE x.source_file=f.source_file) AS differences
    FROM files f LEFT JOIN classified c USING (source_file) GROUP BY f.source_file
)
SELECT c.source_file,
       CASE WHEN a.status IS NULL THEN 'RUN_NOT_FOUND'
            WHEN a.status <> 'completed' THEN 'RUN_NOT_COMPLETED'
            WHEN r.run_id IS NULL THEN 'NO_FILE_AUDIT'
            WHEN (r.source_count,r.accepted_count,r.rejected_count)
                 = (c.raw_rows,c.accepted_rows,c.rejected_rows)
             AND c.differences=0 AND (c.source_file <> 'orders.json' OR t.bad_totals=0)
            THEN 'PASSED' ELSE 'FAILED' END AS result,
       c.raw_rows, c.accepted_rows, c.rejected_rows, c.reasons, c.core_rows, c.differences,
       t.orders_checked, t.bad_totals, t.total_amount, t.revenue
FROM counts c CROSS JOIN attempt a CROSS JOIN totals t
LEFT JOIN audit.file_results r ON r.run_id=a.run_id AND r.source_file=c.source_file
ORDER BY c.source_file;
