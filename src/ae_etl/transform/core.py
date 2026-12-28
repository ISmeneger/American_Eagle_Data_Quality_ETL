"""Build CORE rows from a single delivery without changing RAW or accessing a database."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from ae_etl.extract.reader import FIELDS, SourceRecord
from ae_etl.validation.order_totals import Reconciliation, reconcile_orders

CoreValue = str | int | bool | Decimal | datetime


@dataclass(frozen=True, slots=True)
class CoreRow:
    source_file: str
    record_number: int
    values: dict[str, CoreValue]


@dataclass(frozen=True, slots=True)
class CoreBatch:
    review: Reconciliation
    tables: dict[str, tuple[CoreRow, ...]]


def _convert(field: str, value: object) -> CoreValue:
    """Convert only values already accepted by DQ-002 through DQ-008."""
    if isinstance(value, int):
        return value
    token = str(value).strip()
    if field in {"customer_id", "category_id", "stock_quantity"}:
        return int(Decimal(token))
    if field in {"price", "unit_price"}:
        return Decimal(token)
    if field == "is_active":
        return token == "true"
    if field == "created_at":
        return datetime.fromisoformat(token).astimezone(UTC)
    if field == "email":
        return token.lower()
    return token


def prepare_core(batch: dict[str, list[SourceRecord]]) -> CoreBatch:
    """Keep original row identities separate from the 21 target columns."""
    review = reconcile_orders(batch)
    rejected = review.rejected_records
    tables = {}
    for name, fields in FIELDS.items():
        columns = tuple(field for field in fields if field != "declared_total")
        tables[name.split(".")[0]] = tuple(
            CoreRow(
                name,
                row.record_number,
                {field: _convert(field, row.values[field]) for field in columns},
            )
            for row in batch[name]
            if (name, row.record_number) not in rejected
        )
    return CoreBatch(review, tables)
