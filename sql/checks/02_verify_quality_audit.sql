-- PostgreSQL 16. Read-only. One row per completed quality run and file.
-- For a single attempt, uncomment the run_id filter and paste its UUID.
-- RAW-only runs have no file_results and are intentionally omitted.
WITH per_rule AS (
    SELECT d.run_id, d.source_file, d.rule_code, d.checked_count, d.failed_count,
           count(DISTINCT r.record_number) AS observed_failures
    FROM audit.dq_results AS d
    LEFT JOIN audit.rejection_reasons AS r USING (run_id, source_file, rule_code)
    GROUP BY d.run_id, d.source_file, d.rule_code, d.checked_count, d.failed_count
), per_file AS (
    SELECT run_id, source_file, count(*) AS rules,
           bool_and(failed_count = observed_failures) AS rule_counts_ok,
           string_agg(rule_code || '=' || failed_count, ', ' ORDER BY rule_code)
               FILTER (WHERE failed_count > 0) AS failures
    FROM per_rule GROUP BY run_id, source_file
), rejected AS (
    SELECT run_id, source_file, count(*) AS records, sum(reason_count) AS reasons
    FROM audit.rejected_records GROUP BY run_id, source_file
)
SELECT e.started_at, e.batch_id, e.run_id, f.source_file,
       f.source_count, f.accepted_count, f.rejected_count,
       coalesce(r.reasons, 0) AS reasons, p.rules, p.failures,
       CASE WHEN f.source_count = f.accepted_count + f.rejected_count
                 AND f.rejected_count = coalesce(r.records, 0)
                 AND p.rule_counts_ok
                 AND count(*) OVER (PARTITION BY e.run_id) = 6
                 AND p.rules = CASE f.source_file
                     WHEN 'customers.csv' THEN 4 WHEN 'categories.csv' THEN 4
                     WHEN 'orders.json' THEN 7 WHEN 'order_items.json' THEN 6
                     ELSE 5 END
            THEN 'PASSED' ELSE 'FAILED' END AS audit_balance
FROM audit.etl_runs AS e
JOIN audit.file_results AS f USING (run_id)
LEFT JOIN per_file AS p USING (run_id, source_file)
LEFT JOIN rejected AS r USING (run_id, source_file)
WHERE e.status = 'completed'
-- AND e.run_id = 'paste-run-uuid-here'
ORDER BY e.started_at DESC, e.run_id, f.source_file;

-- Details for rejected records. A clean run has no reasons.
SELECT e.batch_id, e.run_id, r.source_file, r.record_number,
       r.rule_code, r.field_name, r.reason
FROM audit.etl_runs AS e
JOIN audit.rejection_reasons AS r USING (run_id)
WHERE e.status = 'completed'
-- AND e.run_id = 'paste-run-uuid-here'
ORDER BY e.started_at DESC, e.run_id, r.source_file, r.record_number, r.rule_code, r.field_name;
