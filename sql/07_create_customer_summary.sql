-- PostgreSQL 16. Requires the mart schema and CORE tables from scripts 01 and 03.
BEGIN;

CREATE OR REPLACE VIEW mart.customer_summary AS
WITH paid_orders AS (
    SELECT
        o.customer_id,
        o.order_id,
        (o.created_at AT TIME ZONE 'UTC')::date AS purchase_date,
        SUM(i.quantity * i.unit_price) AS order_amount
    FROM core.orders AS o
    JOIN core.order_items AS i ON i.order_id = o.order_id
    WHERE o.status = 'paid'
    GROUP BY o.customer_id, o.order_id, o.created_at
)
SELECT
    c.customer_id,
    COUNT(o.order_id) AS paid_orders,
    COALESCE(SUM(o.order_amount), 0.00) AS total_spent,
    ROUND(AVG(o.order_amount), 2) AS avg_order_value,
    MAX(o.purchase_date) AS last_purchase_date
FROM core.customers AS c
LEFT JOIN paid_orders AS o ON o.customer_id = c.customer_id
GROUP BY c.customer_id;

COMMENT ON VIEW mart.customer_summary IS 'One row per CORE customer, including those without paid orders.';
COMMENT ON COLUMN mart.customer_summary.customer_id IS 'Customer identifier from CORE.';
COMMENT ON COLUMN mart.customer_summary.paid_orders IS 'Number of paid orders, counting each order once.';
COMMENT ON COLUMN mart.customer_summary.total_spent IS 'Total paid in USD at historical line prices, zero without purchases.';
COMMENT ON COLUMN mart.customer_summary.avg_order_value IS 'Mean paid order amount in USD rounded to cents, NULL without purchases.';
COMMENT ON COLUMN mart.customer_summary.last_purchase_date IS 'Latest UTC creation date of a paid order, NULL without purchases.';

COMMIT;
