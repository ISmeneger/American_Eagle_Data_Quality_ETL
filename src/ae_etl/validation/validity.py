"""DQ-003 (source format) and DQ-004 (allowed values) for a v1 delivery."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from ae_etl.extract.reader import FIELDS, SourceRecord

FORMAT = "DQ-003"
DOMAIN = "DQ-004"
_INTEGER = {"customer_id", "category_id", "order_id", "quantity", "stock_quantity"}
_MONEY = {"price", "unit_price", "declared_total"}
_LIMITS = {"email": 120, "product_id": 40, "sku": 32, "size": 12, "status": 20}
_CHOICES = {"status": ("placed", "paid", "cancelled"), "is_active": ("true", "false")}
_DATE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}"
    r"(?::[0-9]{2}(?:[.][0-9]+)?)?(?:Z|[+-][0-9]{2}:?[0-5][0-9])"
)


@dataclass(frozen=True, slots=True)
class FieldViolation:
    record_number: int
    field_name: str
    reason: str


@dataclass(frozen=True, slots=True)
class RuleResult:
    source_file: str
    rule_code: str
    checked_count: int
    violations: tuple[FieldViolation, ...]

    @property
    def failed_count(self) -> int:
        return len({v.record_number for v in self.violations})


def _format_error(name: str, field: str, value: object) -> str | None:
    if field in _INTEGER and name.endswith(".json"):
        return None if type(value) is int else "Expected a JSON integer"
    if not isinstance(value, str):
        return "Expected a string"
    if field in _INTEGER and not re.fullmatch(r"-?[0-9]+", value):
        return "Expected a decimal integer"
    if field in _MONEY and not re.fullmatch(r"-?[0-9]+[.][0-9]{2}", value):
        return "Expected USD with exactly two decimal places"
    if field == "email":
        value = value.lower()
        if not re.fullmatch(r"[^@\s]+@[^@.\s]+(?:\.[^@.\s]+)+", value):
            return "Invalid email format"
    limit = _LIMITS.get(field)
    if field == "name":
        limit = 80 if name == "categories.csv" else 160
    if limit and len(value) > limit:
        return f"Maximum length is {limit}"
    if field == "created_at":
        if not _DATE.fullmatch(value):
            return "Expected ISO date and time with Z or a UTC offset"
        try:
            datetime.fromisoformat(value).astimezone(UTC)
        except (ValueError, OverflowError):
            return "Invalid date, time or offset"
    return None


def _domain_error(field: str, value: str | int) -> str | None:
    if field in _INTEGER:
        minimum = 0 if field == "stock_quantity" else 1
        # Decimal avoids the Python int conversion limit for oversized CSV strings.
        if not minimum <= Decimal(value) <= 2_147_483_647:
            return f"Expected an integer between {minimum} and 2147483647"
    elif field in _MONEY:
        amount = Decimal(value)
        if amount < 0:
            return "Amount must be nonnegative"
        if field != "declared_total" and amount > Decimal("99999999.99"):
            return "Price exceeds NUMERIC(10,2)"
    elif value not in _CHOICES[field]:
        return "Value outside the allowed set"
    return None


def _validate_file(name: str, rows: list[SourceRecord]) -> dict[str, RuleResult]:
    fields = FIELDS[name]
    seen = set()
    checked = {FORMAT: set(), DOMAIN: set()}
    issues = {FORMAT: [], DOMAIN: []}
    for row in rows:
        number = row.record_number
        if row.source_file != name or type(number) is not int or number < 1 or number in seen:
            raise ValueError(f"{name}: invalid source record identity")
        seen.add(number)
        if row.values.keys() != set(fields):
            raise ValueError(f"{name}: unexpected fields at record {number}")
        for field in fields:
            value = row.values[field]
            if isinstance(value, str):
                value = value.strip()
            if value is None or value == "":
                continue  # DQ-002 owns missing values in read_batch output.
            checked[FORMAT].add(number)
            error = _format_error(name, field, value)
            if error:
                issues[FORMAT].append(FieldViolation(number, field, error))
            elif field in _INTEGER or field in _MONEY or field in _CHOICES:
                checked[DOMAIN].add(number)
                error = _domain_error(field, value)
                if error:
                    issues[DOMAIN].append(FieldViolation(number, field, error))
    return {
        code: RuleResult(name, code, len(checked[code]), tuple(issues[code]))
        for code in (FORMAT, DOMAIN)
    }


def validate_validity(batch: dict[str, list[SourceRecord]]) -> dict[str, dict[str, RuleResult]]:
    """Return results by source file and rule. Count a row once per applicable rule."""
    if batch.keys() != FIELDS.keys():
        raise ValueError("Expected all six source files")
    return {name: _validate_file(name, batch[name]) for name in FIELDS}
