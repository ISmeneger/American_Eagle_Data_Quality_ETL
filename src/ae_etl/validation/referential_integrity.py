"""DQ-006: resolve five foreign keys within a single self-contained delivery."""

from collections import defaultdict
from dataclasses import dataclass
from typing import ClassVar, cast

from ae_etl.extract.reader import SourceRecord
from ae_etl.validation.required_fields import CompletenessResult, validate_required_fields
from ae_etl.validation.uniqueness import UniquenessResult, validate_uniqueness
from ae_etl.validation.validity import RuleResult, validate_validity

# Parents precede children so that invalid catalogue rows cannot supply usable keys.
_LINKS = {
    "products.csv": (("category_id", "categories.csv"),),
    "inventory.csv": (("product_id", "products.csv"),),
    "orders.json": (("customer_id", "customers.csv"),),
    "order_items.json": (("order_id", "orders.json"), ("sku", "inventory.csv")),
}


@dataclass(frozen=True, slots=True)
class ReferenceViolation:
    record_number: int
    field_name: str
    parent_file: str
    reason: str


@dataclass(frozen=True, slots=True)
class ReferenceResult:
    source_file: str
    checked_count: int
    violations: tuple[ReferenceViolation, ...]
    rule_code: ClassVar[str] = "DQ-006"

    @property
    def failed_count(self) -> int:
        return len({v.record_number for v in self.violations})


def _key(row: SourceRecord, field: str) -> str | int:
    """Normalize only components already cleared by DQ-002 through DQ-004."""
    value = row.values[field]
    if isinstance(value, str):
        value = value.strip()
        if field in ("customer_id", "category_id"):
            return int(value.lstrip("0"))
    return value


ReferenceChecks = dict[
    str, dict[str, CompletenessResult | RuleResult | UniquenessResult | ReferenceResult]
]


def validate_references(
    batch: dict[str, list[SourceRecord]],
) -> dict[str, ReferenceResult]:
    """Return one summary per child file. No database access or cross-batch lookups."""
    checks = validate_through_references(batch)
    return {name: cast(ReferenceResult, checks[name]["DQ-006"]) for name in _LINKS}


def validate_through_references(batch: dict[str, list[SourceRecord]]) -> ReferenceChecks:
    """Keep all DQ-002 through DQ-006 evidence for downstream checks."""
    required = validate_required_fields(batch)
    validity = validate_validity(batch)
    uniqueness = validate_uniqueness(batch)
    invalid_fields = set()
    rejected = set()
    for name in batch:
        for result in (required[name], *validity[name].values()):
            for violation in result.violations:
                invalid_fields.add((name, violation.record_number, violation.field_name))
                rejected.add((name, violation.record_number))
        rejected.update((name, v.record_number) for v in uniqueness[name].violations)

    summaries = {}
    for child, links in _LINKS.items():
        checked = set()
        issues = []
        for field, parent in links:
            # Retain all original keys, even when another field invalidates the parent.
            index = defaultdict(list)
            for row in batch[parent]:
                if (parent, row.record_number, field) not in invalid_fields:
                    index[_key(row, field)].append(row.record_number)

            for row in batch[child]:
                number = row.record_number
                if (child, number, field) in invalid_fields:
                    continue
                checked.add(number)
                matches = index.get(_key(row, field))
                if not matches:
                    reason = "Parent record missing"
                elif len(matches) > 1:
                    reason = "Ambiguous parent key"
                elif parent != "orders.json" and (parent, matches[0]) in rejected:
                    reason = "Parent record rejected"
                else:
                    # DQ-007 propagates rejection of a uniquely identified order.
                    continue
                issues.append(ReferenceViolation(number, field, parent, reason))
                rejected.add((child, number))
        issues.sort(key=lambda issue: (issue.record_number, issue.field_name))
        summaries[child] = ReferenceResult(child, len(checked), tuple(issues))
    checks: ReferenceChecks = {
        name: {"DQ-002": required[name], **validity[name], "DQ-005": uniqueness[name]}
        for name in batch
    }
    for name, summary in summaries.items():
        checks[name]["DQ-006"] = summary
    return checks
