"""Verify committed run state and rollback using isolated batch identifiers."""

from collections.abc import Iterator
from pathlib import Path
from uuid import UUID, uuid4

import allure
import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from ae_etl.database.audit import audited_run
from ae_etl.extract.reader import SourceError, read_batch

pytestmark = [
    pytest.mark.integration,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("ETL run audit"),
    allure.severity(allure.severity_level.CRITICAL),
]
SAMPLE = Path(__file__).resolve().parents[2] / "data" / "samples" / "valid"


@pytest.fixture
def batch_id(db_engine: Engine) -> Iterator[UUID]:
    """Delete only rows created for this test's random delivery."""
    key = uuid4()
    try:
        yield key
    finally:
        with db_engine.begin() as connection:
            connection.execute(
                text("""
                DELETE FROM audit.file_results AS f USING audit.etl_runs AS r
                WHERE f.run_id = r.run_id AND r.batch_id = :key
            """),
                {"key": key},
            )
            connection.execute(
                text("DELETE FROM audit.etl_runs WHERE batch_id = :key"), {"key": key}
            )


def history(engine: Engine, batch_id: UUID) -> dict:
    with engine.connect() as observer:
        rows = observer.execute(
            text("""
            SELECT run_id, status, started_at, finished_at, error_message
            FROM audit.etl_runs WHERE batch_id = :batch
        """),
            {"batch": batch_id},
        ).mappings()
        return {row["run_id"]: row for row in rows}


@allure.story("Run lifecycle")
@allure.title("Observe running from another connection, then complete extraction")
def test_run_lifecycle(db_engine: Engine, batch_id: UUID):
    with audited_run(db_engine, batch_id) as run:
        with allure.step("Read committed registration from another connection"):
            active = history(db_engine, batch_id)[run.run_id]
            assert active["status"] == "running"
            assert active["finished_at"] is None
        with allure.step("Read all 24 control records"):
            assert sum(map(len, read_batch(SAMPLE).values())) == 24
    result = history(db_engine, batch_id)[run.run_id]
    assert result["status"] == "completed"
    assert result["finished_at"] >= result["started_at"]
    assert result["error_message"] is None


@allure.story("Retry")
@allure.title("Preserve a failed attempt when retrying the same batch")
def test_retry(db_engine: Engine, batch_id: UUID, tmp_path: Path):
    with pytest.raises(SourceError):
        with audited_run(db_engine, batch_id) as first:
            read_batch(tmp_path)
    with audited_run(db_engine, batch_id) as second:
        read_batch(SAMPLE)
    rows = history(db_engine, batch_id)
    assert len(rows) == 2
    assert rows[first.run_id]["status"] == "failed"
    assert rows[first.run_id]["error_message"] == "Missing source file: customers.csv"
    assert rows[second.run_id]["status"] == "completed"


@allure.story("Rollback")
@allure.title("Roll back file statistics while keeping the failed attempt")
@pytest.mark.negative
def test_database_rollback(db_engine: Engine, batch_id: UUID):
    with pytest.raises(IntegrityError) as failure:
        with audited_run(db_engine, batch_id) as run:
            statement = text("""
                INSERT INTO audit.file_results
                    (run_id,source_file,source_count,accepted_count,rejected_count)
                VALUES (:id,:file,3,:accepted,0)
            """)
            run.connection.execute(
                statement, {"id": run.run_id, "file": "customers.csv", "accepted": 3}
            )
            run.connection.execute(
                statement, {"id": run.run_id, "file": "categories.csv", "accepted": 4}
            )
    assert failure.value.orig.sqlstate == "23514"
    row = history(db_engine, batch_id)[run.run_id]
    assert row["status"] == "failed"
    assert row["finished_at"] >= row["started_at"]
    assert row["error_message"] == "Database operation failed"
    with db_engine.connect() as observer:
        assert (
            observer.execute(
                text("SELECT count(*) FROM audit.file_results WHERE run_id=:id"), {"id": run.run_id}
            ).scalar_one()
            == 0
        )


@allure.story("Failure reporting")
@allure.title("Propagate {param_id} and store only a safe summary")
@pytest.mark.negative
@pytest.mark.parametrize(
    ("error", "summary"),
    [
        (RuntimeError("private input"), "Unexpected processing error"),
        (KeyboardInterrupt(), "Execution interrupted"),
        (SourceError("orders.json: private input"), "Invalid source format: orders.json"),
        (SourceError("private input"), "Invalid source format: unknown file"),
    ],
    ids=["unexpected", "interrupt", "invalid-json", "unknown-source"],
)
def test_safe_failure(db_engine: Engine, batch_id: UUID, error: BaseException, summary: str):
    with pytest.raises(type(error)) as failure:
        with audited_run(db_engine, batch_id) as run:
            raise error
    assert failure.value is error
    row = history(db_engine, batch_id)[run.run_id]
    assert row["status"] == "failed"
    assert row["error_message"] == summary


@allure.story("Failure reporting")
@allure.title("Report an unreadable file without storing its path")
@pytest.mark.negative
def test_unreadable_file(db_engine: Engine, batch_id: UUID, tmp_path: Path):
    (tmp_path / "customers.csv").mkdir()
    with pytest.raises(SourceError):
        with audited_run(db_engine, batch_id) as run:
            read_batch(tmp_path)
    assert (
        history(db_engine, batch_id)[run.run_id]["error_message"]
        == "Cannot read source file: customers.csv"
    )


@allure.story("Run lifecycle")
@allure.title("Reject a lost running state and preserve the initial exception")
@pytest.mark.negative
def test_state_conflict(db_engine: Engine, batch_id: UUID):
    with pytest.raises(RuntimeError, match="no longer running") as failure:
        with audited_run(db_engine, batch_id) as run:
            with db_engine.begin() as other:
                other.execute(
                    text("""
                    UPDATE audit.etl_runs SET status='failed', error_message='Cancelled',
                    finished_at=clock_timestamp() WHERE run_id=:id
                """),
                    {"id": run.run_id},
                )
    assert str(run.run_id) in failure.value.__notes__[0]
    assert history(db_engine, batch_id)[run.run_id]["error_message"] == "Cancelled"
