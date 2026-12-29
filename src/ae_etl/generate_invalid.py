"""Generate one controlled order defect in a fresh v1 delivery, without PostgreSQL."""

import argparse
import json
import shutil
from decimal import Decimal
from pathlib import Path

from ae_etl.extract.reader import read_batch
from ae_etl.generate import generate
from ae_etl.validation.order_totals import Reconciliation, reconcile_orders

SCENARIOS = {
    "missing-status": "DQ-002",
    "bad-date": "DQ-003",
    "invalid-item": "DQ-004",
    "duplicate-item": "DQ-005",
    "unknown-sku": "DQ-006",
    "empty-order": "DQ-007",
    "wrong-total": "DQ-008",
}


def generate_invalid(
    output: Path, scenario: str, *, seed: int = 42, customers: int = 100, orders: int = 300
) -> tuple[int, Reconciliation]:
    """Change the first paid order only. Report observed findings, including cascades."""
    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown scenario: {scenario}")
    # The valid generator refuses existing paths. Never clean up a directory we did not create.
    generate(output, seed=seed, customers=customers, orders=orders)
    try:
        headers = output / "orders.json"
        lines = output / "order_items.json"
        orders_data = json.loads(headers.read_text(encoding="utf-8"))
        items = json.loads(lines.read_text(encoding="utf-8"))
        first = orders_data[0]
        target, rows = lines, items
        if scenario in ("missing-status", "bad-date", "wrong-total"):
            target, rows = headers, orders_data
            if scenario == "missing-status":
                first["status"] = ""
            elif scenario == "bad-date":
                first["created_at"] = "2026-02-30T12:00:00Z"
            else:
                first["declared_total"] = str(Decimal(first["declared_total"]) + Decimal("0.01"))
        elif scenario == "invalid-item":
            items[0].update(quantity=0, unit_price="-1.00")
        elif scenario == "duplicate-item":
            items.append(items[0].copy())
        elif scenario == "unknown-sku":
            items[0]["sku"] = "SYN-MISSING"
        else:
            rows = [i for i in items if i["order_id"] != first["order_id"]]
        target.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8", newline="\n")
        batch = read_batch(output)
        review = reconcile_orders(batch)
        return sum(map(len, batch.values())), review
    except BaseException:
        shutil.rmtree(output)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scenario", choices=SCENARIOS, required=True)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--customers", type=int, default=100)
    parser.add_argument("--orders", type=int, default=300)
    args = parser.parse_args()
    try:
        count, review = generate_invalid(**vars(args))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    rejected = len(review.rejected_records)
    reasons = 0
    print(f"scenario={args.scenario} seed={args.seed} output={args.output}")
    for name, rules in review.checks.items():
        for code, check in rules.items():
            for issue in check.violations:
                reasons += 1
                print(
                    f"{name} #{issue.record_number} {code} {issue.field_name or '-'} {issue.reason}"
                )
    print(f"source={count} accepted={count - rejected} rejected={rejected} reasons={reasons}")
    print(f"total_amount={review.total_amount:.2f} revenue={review.revenue:.2f} USD")


if __name__ == "__main__":
    main()
