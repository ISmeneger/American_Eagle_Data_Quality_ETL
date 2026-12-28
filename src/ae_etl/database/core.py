"""Transactional CORE loading for small v1 deliveries under PostgreSQL READ COMMITTED."""

import argparse
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ae_etl.database.audit import BatchConflict, CoreConflict, ReconciliationError, audited_run
from ae_etl.database.connection import create_db_engine
from ae_etl.database.quality import _write_results
from ae_etl.database.reconciliation import verify_delivery
from ae_etl.extract.raw import store_batch
from ae_etl.extract.reader import FIELDS, SourceError, read_batch
from ae_etl.transform.core import CoreBatch, prepare_core
from ae_etl.validation.uniqueness import KEYS

# Fixed identifiers from the source contract, in foreign-key order.
_COLUMNS = {
    name.split(".")[0]: tuple(f for f in fields if f != "declared_total")
    for name, fields in FIELDS.items()
}
_PRIMARY = {name.split(".")[0]: keys[0] for name, keys in KEYS.items()}


@dataclass(frozen=True, slots=True)
class CoreResult:
    batch_id: UUID
    run_id: UUID
    inserted_raw: int
    inserted_core: dict[str, int]
    reused_core: dict[str, int]
    rejected: int
    reasons: int
    total_amount: Decimal
    revenue: Decimal


def _check_orders(db: Connection, prepared: CoreBatch) -> None:
    """Check the complete item set of existing orders before adding any rows."""
    items = {row.values["order_id"]: {} for row in prepared.tables["orders"]}
    for row in prepared.tables["order_items"]:
        v = row.values
        items[v["order_id"]][v["sku"]] = (v["quantity"], v["unit_price"])
    for order_id, expected in items.items():
        result = db.execute(
            text("""
            SELECT i.sku, i.quantity, i.unit_price
            FROM core.orders o LEFT JOIN core.order_items i USING (order_id)
            WHERE o.order_id = :id
        """),
            {"id": order_id},
        )
        actual = {sku: (quantity, price) for sku, quantity, price in result}
        # An existing header without items yields one NULL row from LEFT JOIN.
        if actual and actual != expected:
            raise CoreConflict("Existing order has a different set of items")


def _store_core(db: Connection, prepared: CoreBatch) -> tuple[dict[str, int], dict[str, int]]:
    targets = ", ".join("core." + table for table in _COLUMNS)
    db.execute(text(f"LOCK TABLE {targets} IN SHARE ROW EXCLUSIVE MODE"))
    _check_orders(db, prepared)
    inserted, reused = {}, {}
    for table, columns in _COLUMNS.items():
        names = ", ".join(columns)
        params = ", ".join(":" + field for field in columns)
        where = " AND ".join(f"{field} = :{field}" for field in _PRIMARY[table])
        select = text(f"SELECT {names} FROM core.{table} WHERE {where}")
        insert = text(f"INSERT INTO core.{table} ({names}) VALUES ({params})")
        pending = []
        rows = prepared.tables[table]
        for row in rows:
            existing = db.execute(select, row.values).mappings().one_or_none()
            if existing is None:
                pending.append(row.values)
            elif dict(existing) != row.values:
                raise CoreConflict(f"Existing row differs in core.{table}")
        if pending:
            try:
                db.execute(insert, pending)
            except IntegrityError as exc:
                if getattr(exc.orig, "sqlstate", None) == "23505":
                    raise CoreConflict(f"Unique key conflict in core.{table}") from None
                raise
        inserted[table] = len(pending)
        reused[table] = len(rows) - len(pending)
    return inserted, reused


def load_core(engine: Engine, directory: Path, batch_id: UUID) -> CoreResult:
    """Read once. Commit RAW, accepted CORE rows and audit details together."""
    with audited_run(engine, batch_id) as run:
        batch = read_batch(directory)
        raw = store_batch(run, batch)
        prepared = prepare_core(batch)
        review = prepared.review
        reasons = _write_results(run, raw.counts, review)
        inserted, reused = _store_core(run.connection, prepared)
        verify_delivery(run, batch, prepared, inserted, reused)
        return CoreResult(
            batch_id,
            run.run_id,
            raw.inserted,
            inserted,
            reused,
            len(review.rejected_records),
            reasons,
            review.total_amount,
            review.revenue,
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Commit a validated delivery to RAW, CORE and audit."
    )
    parser.add_argument("--batch-id", type=UUID, required=True)
    parser.add_argument(
        "--source", type=Path, default=Path(__file__).resolve().parents[3] / "data/samples/valid"
    )
    args = parser.parse_args()
    try:
        engine = create_db_engine()
    except (ValueError, SQLAlchemyError):
        parser.exit(1, "Invalid database configuration.\n")
    try:
        result = load_core(engine, args.source, args.batch_id)
    except SourceError:
        parser.exit(1, "Invalid source delivery. Check audit.etl_runs.\n")
    except BatchConflict:
        parser.exit(1, "DQ-010: RAW snapshot conflict.\n")
    except CoreConflict:
        parser.exit(1, "CORE data conflict. Check audit.etl_runs.\n")
    except ReconciliationError:
        parser.exit(1, "DQ-009: source-to-target mismatch.\n")
    except SQLAlchemyError:
        parser.exit(1, "Database operation failed. Check connection settings and audit.etl_runs.\n")
    finally:
        engine.dispose()
    inserted = sum(result.inserted_core.values())
    reused = sum(result.reused_core.values())
    accepted = inserted + reused
    print(f"batch_id={result.batch_id} run_id={result.run_id} status=completed")
    print(
        f"source={accepted + result.rejected} accepted={accepted} rejected={result.rejected} reasons={result.reasons}"
    )
    print(f"inserted_raw={result.inserted_raw} inserted_core={inserted} reused_core={reused}")
    print(f"total_amount={result.total_amount:.2f} revenue={result.revenue:.2f} USD")


if __name__ == "__main__":
    main()
