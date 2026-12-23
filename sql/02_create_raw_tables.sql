-- American Eagle - Data Quality & ETL Testing
-- Run after 01_create_schemas.sql. This script never replaces existing tables.
-- record_number starts at 1 for each file, excluding CSV headers.
-- Use the same batch_id for all six files in one delivery.
-- CSV fields retain their text values, including blanks and leading zeros.
-- JSON payloads retain field types, including nulls and quoted amounts.
-- Business validation takes place after ingestion.

BEGIN;

CREATE TABLE IF NOT EXISTS raw.customers (
    batch_id UUID NOT NULL,
    source_file TEXT NOT NULL CHECK (source_file = 'customers.csv'),
    record_number BIGINT NOT NULL CHECK (record_number > 0),
    loaded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    customer_id TEXT,
    email TEXT,
    PRIMARY KEY (batch_id, source_file, record_number)
);

COMMENT ON TABLE raw.customers IS
    'Source records from customers.csv before business validation.';

CREATE TABLE IF NOT EXISTS raw.categories (
    batch_id UUID NOT NULL,
    source_file TEXT NOT NULL CHECK (source_file = 'categories.csv'),
    record_number BIGINT NOT NULL CHECK (record_number > 0),
    loaded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    category_id TEXT,
    name TEXT,
    PRIMARY KEY (batch_id, source_file, record_number)
);

COMMENT ON TABLE raw.categories IS
    'Source records from categories.csv before business validation.';

CREATE TABLE IF NOT EXISTS raw.products (
    batch_id UUID NOT NULL,
    source_file TEXT NOT NULL CHECK (source_file = 'products.csv'),
    record_number BIGINT NOT NULL CHECK (record_number > 0),
    loaded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    product_id TEXT,
    category_id TEXT,
    name TEXT,
    price TEXT,
    is_active TEXT,
    PRIMARY KEY (batch_id, source_file, record_number)
);

COMMENT ON TABLE raw.products IS
    'Source records from products.csv before business validation.';

CREATE TABLE IF NOT EXISTS raw.inventory (
    batch_id UUID NOT NULL,
    source_file TEXT NOT NULL CHECK (source_file = 'inventory.csv'),
    record_number BIGINT NOT NULL CHECK (record_number > 0),
    loaded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    sku TEXT,
    product_id TEXT,
    size TEXT,
    stock_quantity TEXT,
    PRIMARY KEY (batch_id, source_file, record_number)
);

COMMENT ON TABLE raw.inventory IS
    'Source records from inventory.csv before business validation.';

CREATE TABLE IF NOT EXISTS raw.orders (
    batch_id UUID NOT NULL,
    source_file TEXT NOT NULL CHECK (source_file = 'orders.json'),
    record_number BIGINT NOT NULL CHECK (record_number > 0),
    loaded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    payload JSON NOT NULL CHECK (json_typeof(payload) = 'object'),
    PRIMARY KEY (batch_id, source_file, record_number)
);

COMMENT ON TABLE raw.orders IS
    'Source records from orders.json before business validation.';

CREATE TABLE IF NOT EXISTS raw.order_items (
    batch_id UUID NOT NULL,
    source_file TEXT NOT NULL CHECK (source_file = 'order_items.json'),
    record_number BIGINT NOT NULL CHECK (record_number > 0),
    loaded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    payload JSON NOT NULL CHECK (json_typeof(payload) = 'object'),
    PRIMARY KEY (batch_id, source_file, record_number)
);

COMMENT ON TABLE raw.order_items IS
    'Source records from order_items.json before business validation.';

COMMIT;
