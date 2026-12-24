"""Load or verify RAW and persist DQ-002 through DQ-008 for one v1 delivery."""

import argparse
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from ae_etl.database.audit import Run, audited_run
from ae_etl.database.connection import create_db_engine
from ae_etl.extract.raw import BatchConflict, store_batch
from ae_etl.extract.reader import SourceError, read_batch
from ae_etl.validation.order_totals import Reconciliation, reconcile_orders


@dataclass(frozen=True, slots=True)
class AuditSummary:
    batch_id: UUID
    run_id: UUID
    inserted: int
    source: int
    accepted: int
    rejected: int
    reason_count: int
    total_amount: Decimal
    revenue: Decimal


def _write_results(run: Run, counts: dict[str, int], review: Reconciliation) -> int:
    """Insert parent rows first. Never persist the input values in reason text."""
    rejected = Counter(name for name, _ in review.rejected_records)
    files = []
    rules = []
    reasons = []
    for name, count in counts.items():
        identity = {"run": run.run_id, "file": name}
        files.append(
            {
                **identity,
                "source": count,
                "accepted": count - rejected[name],
                "rejected": rejected[name],
            }
        )
        for code, result in review.checks[name].items():
            key = {**identity, "code": code}
            rules.append({**key, "checked": result.checked_count, "failed": result.failed_count})
            for issue in result.violations:
                reasons.append(
                    {
                        **key,
                        "number": issue.record_number,
                        "field": issue.field_name,
                        "reason": issue.reason,
                    }
                )
    db = run.connection
    db.execute(
        text("""
        INSERT INTO audit.file_results
        (run_id,source_file,source_count,accepted_count,rejected_count)
        VALUES (:run,:file,:source,:accepted,:rejected)
    """),
        files,
    )
    db.execute(
        text("""
        INSERT INTO audit.dq_results
        (run_id,source_file,rule_code,checked_count,failed_count)
        VALUES (:run,:file,:code,:checked,:failed)
    """),
        rules,
    )
    if reasons:
        db.execute(
            text("""
            INSERT INTO audit.rejection_reasons
            (run_id,source_file,rule_code,record_number,field_name,reason)
            VALUES (:run,:file,:code,:number,:field,:reason)
        """),
            reasons,
        )
    return len(reasons)


def audit_delivery(engine: Engine, directory: Path, batch_id: UUID) -> AuditSummary:
    """Commit RAW, per-file counts, rule statistics and reasons atomically."""
    with audited_run(engine, batch_id) as run:
        batch = read_batch(directory)
        load = store_batch(run, batch)
        review = reconcile_orders(batch)
        reason_count = _write_results(run, load.counts, review)
        source = sum(load.counts.values())
        rejected = len(review.rejected_records)
        return AuditSummary(
            batch_id,
            run.run_id,
            load.inserted,
            source,
            source - rejected,
            rejected,
            reason_count,
            review.total_amount,
            review.revenue,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-id", type=UUID, required=True)
    parser.add_argument(
        "--source", type=Path, default=Path(__file__).resolve().parents[3] / "data/samples/valid"
    )
    args = parser.parse_args()
    engine = create_db_engine()
    try:
        result = audit_delivery(engine, args.source, args.batch_id)
    except SourceError:
        parser.exit(1, "Invalid source delivery. Check audit.etl_runs.\n")
    except BatchConflict:
        parser.exit(1, "Batch differs from the stored RAW snapshot.\n")
    except SQLAlchemyError:
        parser.exit(1, "Database operation failed. Check connection settings and audit.etl_runs.\n")
    finally:
        engine.dispose()
    print(f"batch_id={result.batch_id} run_id={result.run_id}")
    print(
        f"source={result.source} inserted={result.inserted} accepted={result.accepted} "
        f"rejected={result.rejected} reasons={result.reason_count}"
    )
    print(f"total_amount={result.total_amount:.2f} revenue={result.revenue:.2f} USD")


if __name__ == "__main__":
    main()
