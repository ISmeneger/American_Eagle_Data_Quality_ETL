"""DQ-009: compare the current delivery with RAW, audit and CORE before commit."""

from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import text

from ae_etl.database.audit import ReconciliationError, Run
from ae_etl.extract.raw import _json
from ae_etl.extract.reader import FIELDS, SourceRecord
from ae_etl.transform.core import CoreBatch
from ae_etl.validation.uniqueness import KEYS


def _require(matches: bool, check: str) -> None:
    if not matches:
        raise ReconciliationError(f"DQ-009: {check}")


def _expected(field: str, value: object) -> object:
    """Independent v1 projection. Never call the production transformation here."""
    token = str(value).strip()
    if field in {"category_id", "customer_id", "order_id", "quantity", "stock_quantity"}:
        return int(Decimal(token))
    if field in {"price", "unit_price"}:
        return Decimal(token)
    if field == "created_at":
        return datetime.fromisoformat(token).astimezone(UTC)
    if field == "email":
        return token.lower()
    if field == "is_active":
        return {"false": False, "true": True}[token]
    return token


def _verify_raw(run: Run, name: str, rows: list[SourceRecord]) -> None:
    table = name.split(".")[0]
    if name.endswith(".json"):
        projection = "payload::text"
        expected = [(name, r.record_number, _json(r.values)) for r in rows]
    else:
        projection = ", ".join(FIELDS[name])
        expected = [(name, r.record_number, *(r.values[f] for f in FIELDS[name])) for r in rows]
    stored = run.connection.execute(
        text(f"""
        SELECT source_file, record_number, {projection}
        FROM raw.{table} WHERE batch_id=:batch ORDER BY record_number FOR SHARE
    """),
        {"batch": run.batch_id},
    ).all()
    _require(stored == expected, f"{name} RAW snapshot")


def verify_delivery(
    run: Run,
    batch: dict[str, list[SourceRecord]],
    prepared: CoreBatch,
    inserted: dict[str, int],
    reused: dict[str, int],
) -> None:
    """Scope all comparisons to this run, its batch and the accepted business keys."""
    db = run.connection
    rejected = prepared.review.rejected_records
    params = {"run": run.run_id}
    persisted = set(
        db.execute(
            text("""
        SELECT source_file,record_number FROM audit.rejected_records WHERE run_id=:run
    """),
            params,
        )
    )
    _require(persisted == rejected, "rejected identities")
    summaries = set(
        db.execute(
            text("""
        SELECT source_file,source_count,accepted_count,rejected_count
        FROM audit.file_results WHERE run_id=:run
    """),
            params,
        )
    )
    expected_counts = set()
    incoming = Counter((r.source_file, r.record_number) for rows in batch.values() for r in rows)
    accepted = Counter(
        (r.source_file, r.record_number) for rows in prepared.tables.values() for r in rows
    )
    _require(incoming == accepted + Counter(rejected), "source partition")
    order_ids = []
    for name, fields in FIELDS.items():
        table = name.split(".")[0]
        source = batch[name]
        _verify_raw(run, name, source)
        rows = prepared.tables[table]
        expected_counts.add((name, len(source), len(rows), len(source) - len(rows)))
        _require(
            min(inserted[table], reused[table]) >= 0
            and inserted[table] + reused[table] == len(rows),
            f"{table} load counts",
        )
        columns = tuple(f for f in fields if f != "declared_total")
        expected = {
            (name, r.record_number): tuple(_expected(f, r.values[f]) for f in columns)
            for r in source
            if (name, r.record_number) not in rejected
        }
        actual = {
            (r.source_file, r.record_number): tuple(r.values.get(f) for f in columns) for r in rows
        }
        _require(actual == expected, f"{table} source mapping")
        # The first key of order_items is order_id. Fetch ALL lines of each accepted order.
        key = KEYS[name][0][0]
        ids = [values[columns.index(key)] for values in expected.values()]
        if table == "orders":
            order_ids = ids
        scope = order_ids if table == "order_items" else ids
        target = db.execute(
            text(f"""
            SELECT {", ".join(columns)} FROM core.{table} WHERE {key} = ANY(:ids)
        """),
            {"ids": scope},
        )
        _require(
            Counter(tuple(row) for row in target) == Counter(expected.values()),
            f"{table} CORE values",
        )
    _require(summaries == expected_counts, "audit file counts")
    totals = db.execute(
        text("""
        SELECT COALESCE(SUM(i.quantity * i.unit_price),0),
               COALESCE(SUM(i.quantity * i.unit_price) FILTER (WHERE o.status='paid'),0)
        FROM core.orders o JOIN core.order_items i USING (order_id)
        WHERE o.order_id = ANY(:ids)
    """),
        {"ids": order_ids},
    ).one()
    _require(totals == (prepared.review.total_amount, prepared.review.revenue), "order totals")
