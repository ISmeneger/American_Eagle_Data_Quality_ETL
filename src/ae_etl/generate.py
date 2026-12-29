"""Generate a reproducible, valid v1 delivery without connecting to PostgreSQL."""

import argparse
import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from faker import Faker

from ae_etl.extract.reader import FIELDS, read_batch
from ae_etl.transform.core import prepare_core

BASE = 1_000_000
START = datetime(2026, 1, 1, tzinfo=UTC)


def _usd(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def _build(seed: int, customers: int, orders: int) -> dict[str, list[dict]]:
    fake = Faker("en_US")
    fake.seed_instance(seed)
    rng = np.random.default_rng(seed)
    data = {name: [] for name in FIELDS}
    for i in range(customers):
        alias = fake.lexify("????????", letters="abcdefghijklmnopqrstuvwxyz")
        data["customers.csv"].append(dict(customer_id=BASE + i, email=f"{alias}.{i}@example.test"))

    prices = {}
    for index, category in enumerate(("Tees", "Hoodies", "Sweaters")):
        data["categories.csv"].append(dict(category_id=BASE + index, name=f"Generated {category}"))
        for model in range(4):
            product = f"SYN-{index}-{model}"
            price = int(rng.integers(500, 15001))
            data["products.csv"].append(
                dict(
                    product_id=product,
                    category_id=BASE + index,
                    name=f"{category} {model + 1}",
                    price=_usd(price),
                    is_active="true",
                )
            )
            for size in ("S", "M", "L"):
                sku = f"{product}-{size}"
                prices[sku] = price
                data["inventory.csv"].append(
                    dict(
                        sku=sku,
                        product_id=product,
                        size=size,
                        stock_quantity=int(rng.integers(0, 101)),
                    )
                )

    skus = list(prices)
    for i in range(orders):
        total = 0
        for j in rng.choice(len(skus), size=int(rng.integers(1, 5)), replace=False):
            sku = skus[j]
            quantity = int(rng.integers(1, 6))
            total += quantity * prices[sku]
            data["order_items.json"].append(
                dict(order_id=BASE + i, sku=sku, quantity=quantity, unit_price=_usd(prices[sku]))
            )
        created = START + timedelta(seconds=int(rng.integers(0, 31 * 86400)))
        data["orders.json"].append(
            dict(
                order_id=BASE + i,
                customer_id=BASE + int(rng.integers(customers)),
                status=("paid", "placed", "cancelled")[i % 3],
                created_at=created.strftime("%Y-%m-%dT%H:%M:%SZ"),
                declared_total=_usd(total),
            )
        )
    return data


def generate(
    output: Path, *, seed: int = 42, customers: int = 100, orders: int = 300
) -> dict[str, int]:
    """Write only into a newly created directory. Remove partial output on failure."""
    for field, value, minimum, maximum in (
        ("seed", seed, 0, 2**32 - 1),
        ("customers", customers, 1, 10000),
        ("orders", orders, 1, 10000),
    ):
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"{field} must be an integer in [{minimum}, {maximum}]")
    output.mkdir()
    try:
        data = _build(seed, customers, orders)
        for name, rows in data.items():
            path = output / name
            if name.endswith(".csv"):
                pd.DataFrame(rows, columns=FIELDS[name]).to_csv(
                    path, index=False, encoding="utf-8", lineterminator="\n"
                )
            else:
                path.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8", newline="\n")
        batch = read_batch(output)
        counts = {name: len(rows) for name, rows in batch.items()}
        if (
            counts != {name: len(rows) for name, rows in data.items()}
            or prepare_core(batch).review.rejected_records
        ):
            raise ValueError("Generated delivery failed validation")
        return counts
    except BaseException:
        shutil.rmtree(output)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, required=True, help="New folder under an existing directory"
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--customers", type=int, default=100)
    parser.add_argument("--orders", type=int, default=300)
    args = parser.parse_args()
    try:
        counts = generate(**vars(args))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"output={args.output} seed={args.seed}")
    for name, count in counts.items():
        print(f"{name}={count}")
    print(f"source={sum(counts.values())} rejected=0")


if __name__ == "__main__":
    main()
