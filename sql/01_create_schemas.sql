-- ==================================================
-- American Eagle - Data Quality & ETL Testing
-- Initialize PostgreSQL schemas
-- ==================================================

BEGIN;

-- Raw source data
CREATE SCHEMA IF NOT EXISTS raw;

-- Validated and transformed data
CREATE SCHEMA IF NOT EXISTS core;

-- Analytical data marts
CREATE SCHEMA IF NOT EXISTS mart;

-- ETL execution history and data quality results
CREATE SCHEMA IF NOT EXISTS audit;

-- Schema descriptions
COMMENT ON SCHEMA raw IS
    'Raw source data before validation and transformation.';

COMMENT ON SCHEMA core IS
    'Validated and normalized business data.';

COMMENT ON SCHEMA mart IS
    'Aggregated data for analytics and reporting.';

COMMENT ON SCHEMA audit IS
    'ETL execution history, rejected records and data quality results.';

COMMIT;