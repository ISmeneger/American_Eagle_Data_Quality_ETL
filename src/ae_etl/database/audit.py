"""Transaction boundaries for one ETL attempt on PostgreSQL."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from ae_etl.extract.reader import FIELDS, SourceError


class BatchConflict(ValueError):
    """The batch ID is already associated with a different RAW snapshot."""


class ReconciliationError(ValueError):
    """DQ-009 failed before transaction commit."""


class CoreConflict(ValueError):
    """A CORE key already belongs to different business data."""


@dataclass(frozen=True, slots=True)
class Run:
    batch_id: UUID
    run_id: UUID
    connection: Connection


def _failure_summary(error: BaseException) -> str:
    """Keep raw inputs, SQL parameters and arbitrary exception messages out of audit."""
    if isinstance(error, BatchConflict):
        return "DQ-010: RAW snapshot conflict"
    if isinstance(error, ReconciliationError):
        return "DQ-009: source-to-target mismatch"
    if isinstance(error, CoreConflict):
        return "CORE data conflict"
    if isinstance(error, SourceError):
        name = str(error).partition(":")[0]
        source = name if name in FIELDS else "unknown file"
        cause = error.__cause__
        if isinstance(cause, FileNotFoundError):
            return f"Missing source file: {source}"
        if isinstance(cause, OSError):
            return f"Cannot read source file: {source}"
        return f"Invalid source format: {source}"
    if isinstance(error, SQLAlchemyError):
        return "Database operation failed"
    if isinstance(error, (KeyboardInterrupt, SystemExit)):
        return "Execution interrupted"
    return "Unexpected processing error"


def _finish(connection: Connection, run_id: UUID, message: str | None) -> None:
    result = connection.execute(
        text("""
            UPDATE audit.etl_runs
            SET status = :status, finished_at = clock_timestamp(), error_message = :message
            WHERE run_id = :run_id AND status = 'running'
        """),
        {"run_id": run_id, "status": "failed" if message else "completed", "message": message},
    )
    if result.rowcount != 1:
        raise RuntimeError(f"Run {run_id} is missing or no longer running")


@contextmanager
def audited_run(engine: Engine, batch_id: UUID) -> Iterator[Run]:
    """Commit registration first. Use run.connection without manual commit or rollback.

    Reuse batch_id when retrying the same delivery. Each attempt has a fresh run_id.
    A database outage during failure recording may leave an attempt running.
    """
    with engine.begin() as registration:
        run_id = registration.execute(
            text("INSERT INTO audit.etl_runs (batch_id) VALUES (:batch_id) RETURNING run_id"),
            {"batch_id": batch_id},
        ).scalar_one()

    try:
        with engine.begin() as connection:
            yield Run(batch_id, run_id, connection)
            _finish(connection, run_id, None)
    except BaseException as error:
        try:
            with engine.begin() as recovery:
                _finish(recovery, run_id, _failure_summary(error))
        except Exception as audit_error:
            error.add_note(
                f"Check audit.etl_runs for {run_id}. Failure recording raised {type(audit_error).__name__}."
            )
        raise
