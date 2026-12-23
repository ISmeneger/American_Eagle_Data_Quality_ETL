-- American Eagle - validated business data, model v1
-- Requires sql/01_create_schemas.sql. Existing definitions are not migrated.
-- ETL must check decimal scale and explicit time zones before casting.
-- Validate order completeness and declared_total before writing each order
-- and its items together. A foreign key alone cannot require a child row.

BEGIN;

CREATE TABLE IF NOT EXISTS core.customers (
    customer_id INTEGER PRIMARY KEY CHECK (customer_id > 0),
    email VARCHAR(120) NOT NULL UNIQUE,
    CONSTRAINT customers_email_normalized CHECK (email = lower(email)),
    CONSTRAINT customers_email_format CHECK (
        email ~ '^[^@[:space:]]+@[^@.[:space:]]+([.][^@.[:space:]]+)+$'
    )
);

COMMENT ON TABLE core.customers IS 'Customers identified by source ID with normalized email.';

CREATE TABLE IF NOT EXISTS core.categories (
    category_id INTEGER PRIMARY KEY CHECK (category_id > 0),
    name VARCHAR(80) NOT NULL UNIQUE,
    CONSTRAINT categories_name_clean CHECK (
        name <> '' AND name !~ '^[[:space:]]|[[:space:]]$'
    )
);

COMMENT ON TABLE core.categories IS 'Catalog categories with case-sensitive names.';

CREATE TABLE IF NOT EXISTS core.products (
    product_id VARCHAR(40) PRIMARY KEY,
    category_id INTEGER NOT NULL REFERENCES core.categories (category_id),
    name VARCHAR(160) NOT NULL,
    price NUMERIC(10, 2) NOT NULL CHECK (price BETWEEN 0 AND 99999999.99),
    is_active BOOLEAN NOT NULL,
    CONSTRAINT products_id_clean CHECK (
        product_id <> '' AND product_id !~ '^[[:space:]]|[[:space:]]$'
    ),
    CONSTRAINT products_name_clean CHECK (
        name <> '' AND name !~ '^[[:space:]]|[[:space:]]$'
    )
);

COMMENT ON TABLE core.products IS 'Catalog models including inactive products.';
COMMENT ON COLUMN core.products.price IS 'Current catalog price in USD.';

CREATE TABLE IF NOT EXISTS core.inventory (
    sku VARCHAR(32) PRIMARY KEY,
    product_id VARCHAR(40) NOT NULL REFERENCES core.products (product_id),
    size VARCHAR(12) NOT NULL,
    stock_quantity INTEGER NOT NULL CHECK (stock_quantity >= 0),
    CONSTRAINT inventory_product_size_unique UNIQUE (product_id, size),
    CONSTRAINT inventory_sku_clean CHECK (
        sku <> '' AND sku !~ '^[[:space:]]|[[:space:]]$'
    ),
    CONSTRAINT inventory_size_clean CHECK (
        size <> '' AND size !~ '^[[:space:]]|[[:space:]]$'
    )
);

COMMENT ON TABLE core.inventory IS 'Current stock per SKU across all locations.';

CREATE TABLE IF NOT EXISTS core.orders (
    order_id INTEGER PRIMARY KEY CHECK (order_id > 0),
    customer_id INTEGER NOT NULL REFERENCES core.customers (customer_id),
    status VARCHAR(20) NOT NULL CHECK (status IN ('placed', 'paid', 'cancelled')),
    created_at TIMESTAMPTZ NOT NULL CHECK (isfinite(created_at))
);

COMMENT ON TABLE core.orders IS 'Orders linked to registered customers.';
COMMENT ON COLUMN core.orders.created_at IS 'Order creation instant. Use UTC for daily reporting.';

CREATE TABLE IF NOT EXISTS core.order_items (
    order_id INTEGER NOT NULL REFERENCES core.orders (order_id),
    sku VARCHAR(32) NOT NULL REFERENCES core.inventory (sku),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price NUMERIC(10, 2) NOT NULL CHECK (unit_price BETWEEN 0 AND 99999999.99),
    PRIMARY KEY (order_id, sku)
);

COMMENT ON TABLE core.order_items IS 'One line per SKU in each order.';
COMMENT ON COLUMN core.order_items.unit_price IS 'Historical unit price in USD at order time.';

COMMIT;
