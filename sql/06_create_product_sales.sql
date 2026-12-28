-- PostgreSQL 16. Requires the mart schema and CORE tables from scripts 01 and 03.
BEGIN;

CREATE OR REPLACE VIEW mart.product_sales AS
WITH product_totals AS (
    SELECT
        p.product_id,
        p.category_id,
        SUM(i.quantity) AS units_sold,
        SUM(i.quantity * i.unit_price) AS revenue
    FROM core.orders AS o
    JOIN core.order_items AS i ON i.order_id = o.order_id
    JOIN core.inventory AS inv ON inv.sku = i.sku
    JOIN core.products AS p ON p.product_id = inv.product_id
    WHERE o.status = 'paid'
    GROUP BY p.product_id, p.category_id
)
SELECT
    product_id,
    category_id,
    units_sold,
    revenue,
    ROUND(
        100 * revenue / NULLIF(SUM(revenue) OVER (PARTITION BY category_id), 0),
        2
    ) AS category_share_pct
FROM product_totals;

COMMENT ON VIEW mart.product_sales IS 'One row per product sold in paid orders across all CORE history.';
COMMENT ON COLUMN mart.product_sales.product_id IS 'Catalog product shared by all of its SKUs.';
COMMENT ON COLUMN mart.product_sales.category_id IS 'Category of the product in CORE.';
COMMENT ON COLUMN mart.product_sales.units_sold IS 'Total units sold across all SKUs of this product.';
COMMENT ON COLUMN mart.product_sales.revenue IS 'Paid sales in USD at historical line prices.';
COMMENT ON COLUMN mart.product_sales.category_share_pct IS 'Percentage of category revenue, NULL for zero category revenue.';

COMMIT;
