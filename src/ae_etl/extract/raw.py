"""Atomic RAW ingestion for small v1 deliveries on PostgreSQL 16."""

import argparse
import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from ae_etl.database.audit import BatchConflict, Run, audited_run
from ae_etl.database.connection import create_db_engine
from ae_etl.extract.reader import FIELDS, SourceError, SourceRecord, read_batch


@dataclass(frozen=True)
class LoadResult:
    batch_id: UUID
    run_id: UUID
    counts: dict[str, int]
    inserted: int


def _json(value: object) -> str:
    """Serialize parsed JSON deterministically without rounding Decimal to float."""
    if isinstance(value, Decimal):
        # Keep 1e0 distinct from the integer 1 when JSON is parsed again (DQ-003).
        token = str(value)
        return token if "." in token or "e" in token.lower() else token + "e0"
    if isinstance(value, dict):
        return (
            "{" + ",".join(json.dumps(k) + ":" + _json(v) for k, v in sorted(value.items())) + "}"
        )
    if isinstance(value, list):
        return "[" + ",".join(_json(v) for v in value) + "]"
    return json.dumps(value, ensure_ascii=True, allow_nan=False)


def store_batch(run: Run, batch: dict[str, list[SourceRecord]]) -> LoadResult:
    """Store or verify a parsed delivery inside the caller's audited transaction."""
    db = run.connection
    params = {"batch": run.batch_id}
    # Serialize retries of the same delivery under PostgreSQL READ COMMITTED.
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(CAST(:batch AS text), 0))"), params
    )
    replay = db.execute(
        text("""
        SELECT EXISTS (SELECT 1 FROM audit.etl_runs
                       WHERE batch_id=:batch AND status='completed')
    """),
        params,
    ).scalar_one()
    counts = {}
    # SQL identifiers come only from the fixed v1 contract. All values are bound.
    for name, fields in FIELDS.items():
        table = "raw." + name.split(".")[0]
        is_json = name.endswith(".json")
        columns = "payload" if is_json else ", ".join(fields)
        projection = "payload::text AS payload" if is_json else columns
        values = "CAST(:payload AS json)" if is_json else ", ".join(":" + f for f in fields)
        rows = []
        for record in batch[name]:
            data = {"payload": _json(record.values)} if is_json else record.values
            rows.append({"source_file": name, "record_number": record.record_number, **data})
        counts[name] = len(rows)
        if rows and not replay:
            db.execute(
                text(f"""
                INSERT INTO {table} (batch_id, source_file, record_number, {columns})
                VALUES (:batch, :source_file, :record_number, {values})
            """),
                [{**params, **row} for row in rows],
            )
        stored = (
            db.execute(
                text(f"""
            SELECT source_file, record_number, {projection} FROM {table}
            WHERE batch_id=:batch ORDER BY record_number
        """),
                params,
            )
            .mappings()
            .all()
        )
        if stored != rows:
            raise BatchConflict(f"{name}: RAW snapshot differs for batch {run.batch_id}")
    return LoadResult(run.batch_id, run.run_id, counts, 0 if replay else sum(counts.values()))


def load_raw(engine: Engine, directory: Path, batch_id: UUID) -> LoadResult:
    """Use one batch ID per immutable delivery and one run ID per attempt."""
    with audited_run(engine, batch_id) as run:
        return store_batch(run, read_batch(directory))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-id", type=UUID, required=True)
    parser.add_argument(
        "--source", type=Path, default=Path(__file__).resolve().parents[3] / "data/samples/valid"
    )
    args = parser.parse_args()
    engine = create_db_engine()
    try:
        result = load_raw(engine, args.source, args.batch_id)
    except (SourceError, BatchConflict) as exc:
        parser.exit(1, f"{exc}\n")
    except SQLAlchemyError:
        parser.exit(1, "Database error. Check connection settings and audit.etl_runs.\n")
    finally:
        engine.dispose()
    print(f"batch_id={result.batch_id} run_id={result.run_id}")
    for name, count in result.counts.items():
        print(f"{name}: {count}")
    print(f"verified={sum(result.counts.values())} inserted={result.inserted}")


if __name__ == "__main__":
    main()
