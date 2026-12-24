"""DQ-007: reject incomplete order groups while preserving original failure reasons."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import ClassVar

from ae_etl.extract.reader import SourceRecord
from ae_etl.validation.referential_integrity import ReferenceChecks, validate_through_references

ORDERS = "orders.json"
ITEMS = "order_items.json"


@dataclass(frozen=True, slots=True)
class OrderViolation:
    record_number: int
    reason: str
    field_name: None = None


@dataclass(frozen=True, slots=True)
class OrderResult:
    source_file: str
    checked_count: int
    violations: tuple[OrderViolation, ...]
    rule_code: ClassVar[str] = "DQ-007"

    @property
    def failed_count(self) -> int:
        # Each eligible record gets at most one additional group-level violation.
        return len(self.violations)


@dataclass(frozen=True, slots=True)
class OrderReview:
    """Keep earlier summaries separate from the two DQ-007 summaries."""

    prior: ReferenceChecks
    results: dict[str, OrderResult]
    # Order ID -> (header record number, sorted item record numbers) for DQ-008.
    candidates: dict[int, tuple[int, tuple[int, ...]]]


def _usable_ids(rows: list[SourceRecord]) -> dict[int, int]:
    """Ignore invalid links, including True and 1.0, which Python treats as equal to 1."""
    return {
        row.record_number: key
        for row in rows
        if type(key := row.values["order_id"]) is int and 1 <= key <= 2_147_483_647
    }


def review_orders(batch: dict[str, list[SourceRecord]]) -> OrderReview:
    """Evaluate DQ-002 through DQ-007 once for a structurally valid delivery."""
    prior = validate_through_references(batch)
    rejected = {
        name: {v.record_number for rule in prior[name].values() for v in rule.violations}
        for name in (ORDERS, ITEMS)
    }
    keys = _usable_ids(batch[ORDERS])
    counts = Counter(keys.values())
    headers = {key: n for n, key in keys.items() if counts[key] == 1}
    groups = defaultdict(list)
    for number, key in _usable_ids(batch[ITEMS]).items():
        if key in headers:
            groups[key].append(number)

    order_issues = []
    item_issues = []
    candidates = {}
    for key, header in headers.items():
        lines = groups[key]
        if not lines:
            order_issues.append(OrderViolation(header, "Order has no items"))
            continue
        bad_lines = rejected[ITEMS].intersection(lines)
        if bad_lines:
            order_issues.append(OrderViolation(header, "Order contains invalid items"))
        if bad_lines or header in rejected[ORDERS]:
            item_issues.extend(
                OrderViolation(n, "Rejected with parent order") for n in lines if n not in bad_lines
            )
        else:
            candidates[key] = (header, tuple(sorted(lines)))

    results = {}
    for name, count, issues in (
        (ORDERS, len(headers), order_issues),
        (ITEMS, sum(map(len, groups.values())), item_issues),
    ):
        issues.sort(key=lambda issue: issue.record_number)
        results[name] = OrderResult(name, count, tuple(issues))
    return OrderReview(prior, results, candidates)


def validate_order_integrity(batch: dict[str, list[SourceRecord]]) -> dict[str, OrderResult]:
    """Return only the new DQ-007 findings, keyed by source file."""
    return review_orders(batch).results
