"""Read one small v1 delivery without normalizing values or writing to PostgreSQL."""

import csv
import json
from dataclasses import dataclass
from decimal import Decimal
from io import StringIO
from pathlib import Path
from typing import NoReturn

FIELDS = {
    "customers.csv": ("customer_id", "email"),
    "categories.csv": ("category_id", "name"),
    "products.csv": ("product_id", "category_id", "name", "price", "is_active"),
    "inventory.csv": ("sku", "product_id", "size", "stock_quantity"),
    "orders.json": ("order_id", "customer_id", "status", "created_at", "declared_total"),
    "order_items.json": ("order_id", "sku", "quantity", "unit_price"),
}


class SourceError(ValueError):
    """Structural failure that stops extraction of the entire delivery."""


@dataclass(frozen=True, slots=True)
class SourceRecord:
    source_file: str
    record_number: int
    values: dict[str, object]


def _read_text(path: Path) -> str:
    try:
        content = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SourceError(f"{path.name}: invalid UTF-8") from exc
    except OSError as exc:
        raise SourceError(f"{path.name}: cannot read file") from exc
    if content.startswith("\ufeff"):
        raise SourceError(f"{path.name}: unexpected UTF-8 BOM")
    if "\r" in content:
        raise SourceError(f"{path.name}: expected LF line endings")
    return content


def _read_csv(name: str, content: str) -> list[SourceRecord]:
    fields = FIELDS[name]
    reader = csv.reader(StringIO(content, newline=""), strict=True)
    records = []
    try:
        if next(reader, None) != list(fields):
            raise SourceError(f"{name}: expected header {','.join(fields)}")
        for number, row in enumerate(reader, 1):
            if len(row) != len(fields):
                raise SourceError(f"{name}: record {number}: expected {len(fields)} fields")
            records.append(SourceRecord(name, number, dict(zip(fields, row, strict=True))))
    except csv.Error as exc:
        raise SourceError(f"{name}: malformed CSV near line {reader.line_num}") from exc
    return records


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _reject_constant(value: str) -> NoReturn:
    raise ValueError(f"invalid JSON constant {value}")


def _read_json(name: str, content: str) -> list[SourceRecord]:
    try:
        rows = json.loads(
            content,
            object_pairs_hook=_unique_keys,
            parse_constant=_reject_constant,
            parse_float=Decimal,
        )
    except (ValueError, RecursionError) as exc:
        raise SourceError(f"{name}: invalid JSON or duplicate key") from exc
    if not isinstance(rows, list):
        raise SourceError(f"{name}: expected an array")
    records = []
    expected = set(FIELDS[name])
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise SourceError(f"{name}: record {number}: expected an object")
        if row.keys() != expected:
            missing = sorted(expected - row.keys())
            extra = len(row.keys() - expected)
            raise SourceError(f"{name}: record {number}: missing={missing}, extra={extra}")
        records.append(SourceRecord(name, number, row))
    return records


def read_batch(directory: Path) -> dict[str, list[SourceRecord]]:
    """Return all six sources together. Empty arrays and header-only CSVs retain their keys."""
    batch = {}
    for name in FIELDS:
        content = _read_text(directory / name)
        read = _read_csv if name.endswith(".csv") else _read_json
        batch[name] = read(name, content)
    return batch
