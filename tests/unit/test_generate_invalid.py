"""Check the exact rejection set and amounts for each controlled defect."""

import json
import runpy
import sys
from collections import Counter
from decimal import Decimal

import allure
import pytest

from ae_etl import generate_invalid as gen
from ae_etl.extract.reader import read_batch
from ae_etl.generate import generate
from ae_etl.transform.core import prepare_core

pytestmark = [
    pytest.mark.unit,
    pytest.mark.negative,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("Synthetic data"),
]

ORDERS = "orders.json"
ITEMS = "order_items.json"
PARENT = (ORDERS, 1, "DQ-007", None)
SIBLINGS = [(ITEMS, n, "DQ-007", None) for n in (2, 3)]
CHILDREN = [(ITEMS, 1, "DQ-007", None), *SIBLINGS]


@pytest.fixture(scope="module")
def baseline(tmp_path_factory):
    folder = tmp_path_factory.mktemp("reference") / "valid"
    generate(folder)
    return folder


@pytest.mark.parametrize(
    "scenario,source,expected",
    [
        ("missing-status", 1200, [(ORDERS, 1, "DQ-002", "status"), *CHILDREN]),
        ("bad-date", 1200, [(ORDERS, 1, "DQ-003", "created_at"), *CHILDREN]),
        (
            "invalid-item",
            1200,
            [
                PARENT,
                (ITEMS, 1, "DQ-004", "quantity"),
                (ITEMS, 1, "DQ-004", "unit_price"),
                *SIBLINGS,
            ],
        ),
        (
            "duplicate-item",
            1201,
            [
                PARENT,
                (ITEMS, 1, "DQ-005", "order_id, sku"),
                (ITEMS, 750, "DQ-005", "order_id, sku"),
                *SIBLINGS,
            ],
        ),
        ("unknown-sku", 1200, [PARENT, (ITEMS, 1, "DQ-006", "sku"), *SIBLINGS]),
        ("empty-order", 1197, [PARENT]),
        ("wrong-total", 1200, [(ORDERS, 1, "DQ-008", "declared_total"), *CHILDREN]),
    ],
)
@allure.title("Synthetic delivery | Exact rejection reasons and revenue · {scenario}")
def test_defect(tmp_path, baseline, scenario, source, expected):
    output = tmp_path / "invalid"
    count, review = gen.generate_invalid(output, scenario)
    assert count == source
    actual = Counter(
        (name, v.record_number, code, v.field_name)
        for name, rules in review.checks.items()
        for code, result in rules.items()
        for v in result.violations
    )
    assert actual == Counter(expected)
    assert review.rejected_records == {(name, n) for name, n, _, _ in expected}
    assert count - len(review.rejected_records) == 1196
    assert review.total_amount == Decimal("148567.61")
    assert review.revenue == Decimal("50021.59")
    assert {p.name for p in output.iterdir()} == {p.name for p in baseline.iterdir()}
    for path in baseline.iterdir():
        if path.suffix == ".csv":
            assert path.read_bytes() == (output / path.name).read_bytes()
        else:

            def unaffected(file):
                return [
                    r
                    for r in json.loads(file.read_text(encoding="utf-8"))
                    if r["order_id"] != 1000000
                ]

            assert unaffected(path) == unaffected(output / path.name)
    prepared = prepare_core(read_batch(output))
    assert len(prepared.tables["orders"]) == 299
    assert len(prepared.tables["order_items"]) == 746
    assert all(
        row.values["order_id"] != 1000000
        for table in ("orders", "order_items")
        for row in prepared.tables[table]
    )


def test_single_order(tmp_path):
    count, review = gen.generate_invalid(
        tmp_path / "one", "empty-order", seed=43, customers=1, orders=1
    )
    assert count == 53
    assert review.rejected_records == {(ORDERS, 1)}
    assert review.revenue == review.total_amount == 0


def test_invalid_scenario(tmp_path):
    with pytest.raises(ValueError, match="Unknown scenario"):
        gen.generate_invalid(tmp_path / "unknown", "unknown")
    assert not list(tmp_path.iterdir())


def test_failed_read(tmp_path, monkeypatch):
    def fail(path):
        raise OSError("read failed")

    monkeypatch.setattr(gen, "read_batch", fail)
    with pytest.raises(OSError, match="read failed"):
        gen.generate_invalid(tmp_path / "error", "bad-date", orders=1)
    assert not list(tmp_path.iterdir())


def test_cli(tmp_path, monkeypatch, capsys):
    output = tmp_path / "delivery"
    monkeypatch.setattr(
        sys, "argv", ["generate_invalid", "--output", str(output), "--scenario", "invalid-item"]
    )
    runpy.run_path(gen.__file__, run_name="__main__")
    report = capsys.readouterr().out
    assert "source=1200 accepted=1196 rejected=4 reasons=5" in report
    assert "total_amount=148567.61 revenue=50021.59 USD" in report
    before = {p.name: p.read_bytes() for p in output.iterdir()}
    with pytest.raises(SystemExit) as exc:
        gen.main()
    assert exc.value.code == 2
    assert before == {p.name: p.read_bytes() for p in output.iterdir()}
