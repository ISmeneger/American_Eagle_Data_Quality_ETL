-- PostgreSQL 16. Requires the mart schema and CORE tables from scripts 01 and 03.
BEGIN;

CREATE OR REPLACE VIEW mart.daily_sales AS
WITH paid_orders AS (
    SELECT
        o.order_id,
        (o.created_at AT TIME ZONE 'UTC')::date AS sale_date,
        SUM(i.quantity) AS order_units,
        SUM(i.quantity * i.unit_price) AS order_amount
    FROM core.orders AS o
    JOIN core.order_items AS i ON i.order_id = o.order_id
    WHERE o.status = 'paid'
    GROUP BY o.order_id, o.created_at
)
SELECT
    sale_date,
    COUNT(*) AS paid_orders,
    SUM(order_units)::bigint AS units_sold,
    SUM(order_amount) AS revenue,
    ROUND(AVG(order_amount), 2) AS avg_order_value
FROM paid_orders
GROUP BY sale_date;

COMMENT ON VIEW mart.daily_sales IS 'One row per UTC creation date with paid orders in CORE.';
COMMENT ON COLUMN mart.daily_sales.sale_date IS 'Order creation date in UTC.';
COMMENT ON COLUMN mart.daily_sales.paid_orders IS 'Paid orders counted once per order ID.';
COMMENT ON COLUMN mart.daily_sales.units_sold IS 'Sum of quantities across paid order lines.';
COMMENT ON COLUMN mart.daily_sales.revenue IS 'Paid sales in USD at historical line prices.';
COMMENT ON COLUMN mart.daily_sales.avg_order_value IS 'Mean paid order amount in USD rounded to cents.';

COMMIT;
