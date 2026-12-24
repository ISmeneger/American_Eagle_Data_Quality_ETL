"""DQ-005: detect every member of each duplicate key group in one v1 delivery."""

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import ClassVar

from ae_etl.extract.reader import FIELDS, SourceRecord

KEYS = {
    "customers.csv": (("customer_id",), ("email",)),
    "categories.csv": (("category_id",), ("name",)),
    "products.csv": (("product_id",),),
    "inventory.csv": (("sku",), ("product_id", "size")),
    "orders.json": (("order_id",),),
    "order_items.json": (("order_id", "sku"),),
}
_LIMITS = {"email": 120, "name": 80, "product_id": 40, "sku": 32, "size": 12}
_EMAIL = re.compile(r"[^@\s]+@[^@.\s]+(?:\.[^@.\s]+)+")
_MAX_ID = 2_147_483_647


@dataclass(frozen=True, slots=True)
class DuplicateKey:
    """Identify the affected source row and key without storing its value."""

    record_number: int
    fields: tuple[str, ...]
    reason: ClassVar[str] = "Duplicate business key within batch"

    @property
    def field_name(self) -> str:
        return ", ".join(self.fields)


@dataclass(frozen=True, slots=True)
class UniquenessResult:
    """Count each record once, even if several independent keys collide."""

    source_file: str
    checked_count: int
    violations: tuple[DuplicateKey, ...]
    rule_code: ClassVar[str] = "DQ-005"

    @property
    def failed_count(self) -> int:
        return len({issue.record_number for issue in self.violations})


def _component(field: str, value: object) -> int | str | None:
    """Return None for unusable components. Other rules diagnose missing or invalid data."""
    if field == "order_id":
        # JSON booleans must never compare equal to integer order IDs.
        return value if type(value) is int and 0 < value <= _MAX_ID else None
    if not isinstance(value, str):
        return None
    token = value.strip()
    if field in ("customer_id", "category_id"):
        if not re.fullmatch("[0-9]+", token):
            return None
        digits = token.lstrip("0")
        if not digits or len(digits) > 10:
            return None
        number = int(digits)
        return number if number <= _MAX_ID else None
    if field == "email":
        token = token.lower()
        if not _EMAIL.fullmatch(token):
            return None
    return token if 0 < len(token) <= _LIMITS[field] else None


def _check_file(name: str, rows: list[SourceRecord]) -> UniquenessResult:
    seen = set()
    checked = set()
    groups = defaultdict(list)
    expected = set(FIELDS[name])
    for row in rows:
        number = row.record_number
        if row.source_file != name or type(number) is not int or number < 1 or number in seen:
            raise ValueError(f"{name}: invalid source record identity")
        seen.add(number)
        if row.values.keys() != expected:
            raise ValueError(f"{name}: unexpected fields at record {number}")
        for fields in KEYS[name]:
            key = tuple(_component(field, row.values[field]) for field in fields)
            if None not in key:
                checked.add(number)
                groups[fields, key].append(number)

    issues = [
        DuplicateKey(number, fields)
        for (fields, _), numbers in groups.items()
        if len(numbers) > 1
        for number in numbers
    ]
    issues.sort(key=lambda issue: (issue.record_number, issue.fields))
    return UniquenessResult(name, len(checked), tuple(issues))


def validate_uniqueness(batch: dict[str, list[SourceRecord]]) -> dict[str, UniquenessResult]:
    """Check one read_batch result. A row is checked if at least one key is usable."""
    if batch.keys() != FIELDS.keys():
        raise ValueError("Expected all six source files")
    return {name: _check_file(name, batch[name]) for name in FIELDS}
