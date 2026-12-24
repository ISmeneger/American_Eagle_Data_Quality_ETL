"""DQ-008: reconcile eligible orders and propagate mismatches to their items."""

from dataclasses import dataclass, replace
from decimal import Context, Decimal, localcontext

from ae_etl.extract.reader import SourceRecord
from ae_etl.validation.order_integrity import (
    ITEMS,
    ORDERS,
    OrderResult,
    OrderViolation,
    review_orders,
)
from ae_etl.validation.referential_integrity import ReferenceResult
from ae_etl.validation.required_fields import CompletenessResult
from ae_etl.validation.uniqueness import UniquenessResult
from ae_etl.validation.validity import FieldViolation, RuleResult

Summary = CompletenessResult | RuleResult | UniquenessResult | ReferenceResult | OrderResult
_ZERO = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class OrderComparison:
    order_id: int
    record_number: int
    item_numbers: tuple[int, ...]
    status: str
    declared_total: Decimal
    calculated_total: Decimal
    difference: Decimal


@dataclass(frozen=True, slots=True)
class Reconciliation:
    """In-memory results through DQ-008. Totals include only accepted orders."""

    checks: dict[str, dict[str, Summary]]
    comparisons: tuple[OrderComparison, ...]
    total_amount: Decimal
    revenue: Decimal

    @property
    def rejected_records(self) -> frozenset[tuple[str, int]]:
        return frozenset(
            (name, issue.record_number)
            for name, rules in self.checks.items()
            for result in rules.values()
            for issue in result.violations
        )


def reconcile_orders(batch: dict[str, list[SourceRecord]]) -> Reconciliation:
    """Evaluate DQ-002 through DQ-008 once. Skip incomplete and invalid groups."""
    review = review_orders(batch)
    checks: dict[str, dict[str, Summary]] = {
        name: dict(rules) for name, rules in review.prior.items()
    }
    headers = {row.record_number: row.values for row in batch[ORDERS]}
    lines = {row.record_number: row.values for row in batch[ITEMS]}
    item_result = review.results[ITEMS]
    item_issues = list(item_result.violations)
    comparisons = []
    mismatches = []
    total = revenue = _ZERO

    # At most 10 digits each for quantity and unit cents, plus carry for the batch.
    # Declared amounts have no unit-price cap. Allow for all their digits too.
    precision = max(
        21 + len(str(len(lines))),
        max((len(headers[n]["declared_total"]) for n, _ in review.candidates.values()), default=0),
    )
    with localcontext(Context(prec=precision)):
        for order_id, (number, positions) in sorted(review.candidates.items()):
            header = headers[number]
            status = header["status"].strip()
            declared = Decimal(header["declared_total"].strip())
            calculated = sum(
                (Decimal(lines[i]["unit_price"].strip()) * lines[i]["quantity"] for i in positions),
                _ZERO,
            )
            difference = declared - calculated
            comparisons.append(
                OrderComparison(
                    order_id, number, positions, status, declared, calculated, difference
                )
            )
            if difference:
                mismatches.append(
                    FieldViolation(number, "declared_total", "Order total differs from item sum")
                )
                item_issues.extend(
                    OrderViolation(i, "Rejected with parent order") for i in positions
                )
            else:
                total += calculated
                if status == "paid":
                    revenue += calculated

    checks[ORDERS]["DQ-007"] = review.results[ORDERS]
    checks[ITEMS]["DQ-007"] = replace(
        item_result, violations=tuple(sorted(item_issues, key=lambda issue: issue.record_number))
    )
    checks[ORDERS]["DQ-008"] = RuleResult(
        ORDERS,
        "DQ-008",
        len(comparisons),
        tuple(sorted(mismatches, key=lambda issue: issue.record_number)),
    )
    return Reconciliation(checks, tuple(comparisons), total, revenue)
