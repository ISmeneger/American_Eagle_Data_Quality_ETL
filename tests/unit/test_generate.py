"""Offline checks for the synthetic v1 source generator."""

import json
import runpy
import sys
from collections import defaultdict
from decimal import Decimal

import allure
import pytest

from ae_etl import generate
from ae_etl.extract.reader import FIELDS, read_batch
from ae_etl.transform.core import prepare_core

pytestmark = [
    pytest.mark.unit,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("Synthetic data"),
]


def test_default_delivery(tmp_path):
    folder = tmp_path / "delivery"
    counts = generate.generate(folder)
    assert counts == {
        "customers.csv": 100,
        "categories.csv": 3,
        "products.csv": 12,
        "inventory.csv": 36,
        "orders.json": 300,
        "order_items.json": 749,
    }
    assert {p.name for p in folder.iterdir()} == set(FIELDS)
    batch = read_batch(folder)
    review = prepare_core(batch).review
    assert not review.rejected_records
    assert all(r.values["email"].endswith("@example.test") for r in batch["customers.csv"])
    orders = json.loads((folder / "orders.json").read_text(encoding="utf-8"))
    items = json.loads((folder / "order_items.json").read_text(encoding="utf-8"))
    totals = defaultdict(Decimal)
    keys = set()
    for item in items:
        key = item["order_id"], item["sku"]
        assert key not in keys
        keys.add(key)
        totals[item["order_id"]] += item["quantity"] * Decimal(item["unit_price"])
    assert totals == {order["order_id"]: Decimal(order["declared_total"]) for order in orders}
    assert {o["status"] for o in orders} == {"paid", "placed", "cancelled"}
    assert sum(totals[o["order_id"]] for o in orders if o["status"] == "paid") == review.revenue


def test_repeatability(tmp_path):
    def files(seed):
        folder = tmp_path / str(seed)
        generate.generate(folder, seed=seed, customers=4, orders=8)
        return {p.name: p.read_bytes() for p in folder.iterdir()}

    first = files(0)
    assert first != files(1)
    generate.generate(tmp_path / "repeat", seed=0, customers=4, orders=8)
    assert first == {p.name: p.read_bytes() for p in (tmp_path / "repeat").iterdir()}


@pytest.mark.negative
@pytest.mark.parametrize(
    "field,value",
    [
        ("customers", 0),
        ("orders", 0),
        ("seed", -1),
        ("seed", 2**32),
        ("orders", 10001),
        ("customers", 10001),
        ("customers", True),
    ],
)
def test_limits(tmp_path, field, value):
    folder = tmp_path / "invalid"
    with pytest.raises(ValueError, match=field):
        generate.generate(folder, **{field: value})
    assert not folder.exists()


@pytest.mark.negative
def test_refuse_existing(tmp_path):
    original = tmp_path / "orders.json"
    original.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        generate.generate(tmp_path)
    assert list(tmp_path.iterdir()) == [original] and original.read_bytes() == b"keep"


@pytest.mark.negative
@pytest.mark.parametrize("defect", ["missing", "invalid"])
def test_cleanup(tmp_path, monkeypatch, defect):
    def corrupt(path):
        batch = read_batch(path)
        if defect == "missing":
            batch["orders.json"].clear()
        else:
            batch["order_items.json"][0].values["quantity"] = 0
        return batch

    monkeypatch.setattr(generate, "read_batch", corrupt)
    folder = tmp_path / "broken"
    with pytest.raises(ValueError, match="failed validation"):
        generate.generate(folder, customers=1, orders=1)
    assert not folder.exists()


def test_cli(tmp_path, monkeypatch, capsys):
    folder = tmp_path / "cli"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "generate",
            "--output",
            str(folder),
            "--customers",
            "1",
            "--orders",
            "1",
            "--seed",
            "4294967295",
        ],
    )
    runpy.run_path(generate.__file__, run_name="__main__")
    assert "rejected=0" in capsys.readouterr().out
    assert len(read_batch(folder)["orders.json"]) == 1
    with pytest.raises(SystemExit) as error:
        generate.main()
    assert error.value.code == 2
