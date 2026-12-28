-- PostgreSQL 16. Run this entire read-only statement after scripts 05-07.
-- Scope: all committed CORE data visible to this statement, across all batches.
-- A difference counts one business key. The sample shows the first bad key.
WITH paid AS (
    SELECT order_id, customer_id, (created_at AT TIME ZONE 'UTC')::date AS sale_date
    FROM core.orders
    WHERE status = 'paid'
),
lines AS (
    SELECT o.order_id, o.customer_id, o.sale_date, i.sku, i.quantity,
           i.quantity * i.unit_price AS amount
    FROM paid o
    JOIN core.order_items i USING (order_id)
),
-- Do not silently lose paid orders without lines, even if all views omit them.
incomplete AS (
    SELECT order_id FROM paid
    EXCEPT
    SELECT order_id FROM lines
),
-- Count distinct orders directly on lines, independently of the view CTEs.
daily AS (
    SELECT sale_date, COUNT(DISTINCT order_id) AS paid_orders,
           SUM(quantity) AS units_sold, SUM(amount) AS revenue,
           ROUND(SUM(amount) / COUNT(DISTINCT order_id), 2) AS avg_order_value
    FROM lines
    GROUP BY sale_date
),
customers AS (
    SELECT c.customer_id, COUNT(DISTINCT l.order_id) AS paid_orders,
           COALESCE(SUM(l.amount), 0.00) AS total_spent,
           ROUND(SUM(l.amount) / NULLIF(COUNT(DISTINCT l.order_id), 0), 2) AS avg_order_value,
           MAX(l.sale_date) AS last_purchase_date
    FROM core.customers c
    LEFT JOIN lines l USING (customer_id)
    GROUP BY c.customer_id
),
-- Compute category totals directly from lines, without using the view's window.
sales AS (
    SELECT p.product_id, p.category_id, l.quantity, l.amount
    FROM lines l
    JOIN core.inventory i USING (sku)
    JOIN core.products p USING (product_id)
),
categories AS (
    SELECT category_id, SUM(amount) AS category_amount
    FROM sales
    GROUP BY category_id
),
products AS (
    SELECT s.product_id, s.category_id, SUM(s.quantity) AS units_sold,
           SUM(s.amount) AS revenue,
           ROUND(100 * SUM(s.amount) / NULLIF(c.category_amount, 0), 2) AS category_share_pct
    FROM sales s
    JOIN categories c USING (category_id)
    GROUP BY s.product_id, s.category_id, c.category_amount
),
-- JSONB preserves NULL fields and compares decimal values independent of scale.
expected(view_name, business_key, payload) AS (
    SELECT 'daily_sales', to_jsonb(d.sale_date), to_jsonb(d) FROM daily d
    UNION ALL
    SELECT 'product_sales', to_jsonb(p.product_id), to_jsonb(p) FROM products p
    UNION ALL
    SELECT 'customer_summary', to_jsonb(c.customer_id), to_jsonb(c) FROM customers c
),
actual(view_name, business_key, payload) AS (
    SELECT 'daily_sales', to_jsonb(d.sale_date), to_jsonb(d) FROM mart.daily_sales d
    UNION ALL
    SELECT 'product_sales', to_jsonb(p.product_id), to_jsonb(p) FROM mart.product_sales p
    UNION ALL
    SELECT 'customer_summary', to_jsonb(c.customer_id), to_jsonb(c) FROM mart.customer_summary c
),
by_key AS (
    SELECT view_name, business_key, COUNT(*) AS copies,
           JSONB_AGG(payload ORDER BY payload) AS observed
    FROM actual
    GROUP BY view_name, business_key
),
compared AS (
    SELECT view_name, business_key, e.payload, a.copies, a.observed,
           CASE
               WHEN e.payload IS NULL THEN 'unexpected'
               WHEN a.copies IS NULL THEN 'missing'
               WHEN a.copies > 1 THEN 'duplicate'
               WHEN e.payload IS DISTINCT FROM (a.observed -> 0) THEN 'changed'
           END AS issue
    FROM expected e
    FULL JOIN by_key a USING (view_name, business_key)
),
sample AS (
    SELECT DISTINCT ON (view_name) view_name,
           JSONB_BUILD_OBJECT('issue', issue, 'key', business_key,
                              'expected', payload, 'actual', observed) AS example
    FROM compared
    WHERE issue IS NOT NULL
    ORDER BY view_name, business_key
),
summary AS (
    SELECT v.view_name, COUNT(c.payload) AS expected_rows,
           COALESCE(SUM(c.copies), 0) AS actual_rows, COUNT(c.issue) AS differences
    FROM (VALUES ('daily_sales'), ('product_sales'), ('customer_summary')) AS v(view_name)
    LEFT JOIN compared c USING (view_name)
    GROUP BY v.view_name
),
source_check AS (
    SELECT COUNT(*) AS paid_without_items, MIN(order_id) AS first_incomplete_order
    FROM incomplete
)
SELECT s.view_name,
       CASE WHEN s.differences = 0 AND q.paid_without_items = 0
            THEN 'PASSED' ELSE 'FAILED' END AS result,
       s.expected_rows, s.actual_rows, s.differences,
       q.paid_without_items, q.first_incomplete_order, x.example
FROM summary s
CROSS JOIN source_check q
LEFT JOIN sample x USING (view_name)
ORDER BY s.view_name;
