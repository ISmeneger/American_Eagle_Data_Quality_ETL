-- American Eagle - ETL run history and data quality, model v1
-- Requires sql/01_create_schemas.sql. Run as the owner of schema audit.
-- Register and commit the run before loading. On rollback, record failure
-- in a separate transaction. Never log credentials or raw personal data.

BEGIN;

CREATE TABLE IF NOT EXISTS audit.etl_runs (
    run_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    batch_id UUID NOT NULL,
    started_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    finished_at TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'completed', 'failed')),
    error_message TEXT,
    CONSTRAINT etl_runs_time_order CHECK (finished_at >= started_at),
    CONSTRAINT etl_runs_state CHECK (
        (status = 'running' AND finished_at IS NULL AND error_message IS NULL)
        OR (status = 'completed' AND finished_at IS NOT NULL AND error_message IS NULL)
        OR (status = 'failed' AND finished_at IS NOT NULL
            AND error_message IS NOT NULL AND error_message ~ '[^[:space:]]')
    )
);

CREATE INDEX IF NOT EXISTS etl_runs_batch_idx ON audit.etl_runs (batch_id, started_at);
COMMENT ON TABLE audit.etl_runs IS
    'One row per attempt. A completed run may contain rejected rows.';
COMMENT ON COLUMN audit.etl_runs.batch_id IS
    'Stable identifier of the same input delivery across retries.';

CREATE TABLE IF NOT EXISTS audit.file_results (
    run_id UUID NOT NULL REFERENCES audit.etl_runs (run_id),
    source_file TEXT NOT NULL CHECK (source_file IN (
        'customers.csv', 'categories.csv', 'products.csv',
        'inventory.csv', 'orders.json', 'order_items.json'
    )),
    source_count BIGINT NOT NULL CHECK (source_count >= 0),
    accepted_count BIGINT NOT NULL CHECK (accepted_count >= 0),
    rejected_count BIGINT NOT NULL CHECK (rejected_count >= 0),
    PRIMARY KEY (run_id, source_file),
    CONSTRAINT file_results_balance CHECK (source_count = accepted_count + rejected_count)
);

COMMENT ON TABLE audit.file_results IS
    'Final counts per input file. Count each rejected record once.';

CREATE TABLE IF NOT EXISTS audit.dq_results (
    run_id UUID NOT NULL,
    source_file TEXT NOT NULL,
    rule_code TEXT NOT NULL CHECK (rule_code ~ '[^[:space:]]'),
    checked_count BIGINT NOT NULL CHECK (checked_count >= 0),
    failed_count BIGINT NOT NULL CHECK (failed_count BETWEEN 0 AND checked_count),
    PRIMARY KEY (run_id, source_file, rule_code),
    FOREIGN KEY (run_id, source_file) REFERENCES audit.file_results (run_id, source_file)
);

COMMENT ON TABLE audit.dq_results IS
    'One result per executed rule and file. Counts across rules may overlap.';

CREATE TABLE IF NOT EXISTS audit.rejection_reasons (
    reason_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id UUID NOT NULL,
    source_file TEXT NOT NULL,
    record_number BIGINT NOT NULL CHECK (record_number > 0),
    rule_code TEXT NOT NULL,
    field_name TEXT CHECK (field_name ~ '[^[:space:]]'),
    reason TEXT NOT NULL CHECK (reason ~ '[^[:space:]]'),
    FOREIGN KEY (run_id, source_file, rule_code)
        REFERENCES audit.dq_results (run_id, source_file, rule_code),
    CONSTRAINT rejection_reasons_unique UNIQUE NULLS NOT DISTINCT
        (run_id, source_file, record_number, rule_code, field_name, reason)
);

COMMENT ON TABLE audit.rejection_reasons IS
    'One reason per violation. Use a null field name for record-level errors.';

CREATE OR REPLACE VIEW audit.rejected_records AS
SELECT r.run_id, e.batch_id, r.source_file, r.record_number, count(*) AS reason_count
FROM audit.rejection_reasons AS r
JOIN audit.etl_runs AS e ON e.run_id = r.run_id
GROUP BY r.run_id, e.batch_id, r.source_file, r.record_number;

COMMENT ON VIEW audit.rejected_records IS
    'One rejected source record per attempt. Locate original values in raw by batch, file and number.';

COMMIT;
