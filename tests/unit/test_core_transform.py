"""Verify the boundary between source validation and the CORE schema."""

from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from shutil import copyfile, copytree

import allure
import pytest

from ae_etl.extract.reader import FIELDS, SourceError, read_batch
from ae_etl.transform.core import prepare_core

pytestmark = [
    pytest.mark.unit,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("CORE transformation"),
]
SAMPLES = Path(__file__).resolve().parents[2] / "data" / "samples"
VALID = SAMPLES / "valid"


@allure.title("TC-01 | Map all 21 CORE fields and preserve historical prices")
def test_core_columns():
    result = prepare_core(read_batch(VALID))
    tables = result.tables
    assert {name: len(rows) for name, rows in tables.items()} == {
        "customers": 3,
        "categories": 3,
        "products": 5,
        "inventory": 6,
        "orders": 3,
        "order_items": 4,
    }
    expected = {
        "customers": {"customer_id": 1, "email": "demo.alex@example.test"},
        "categories": {"category_id": 1, "name": "Men"},
        "products": {
            "product_id": "1142_2334_200",
            "category_id": 1,
            "name": "AE Graphic Crew Neck Sweater",
            "price": Decimal("49.95"),
            "is_active": True,
        },
        "inventory": {
            "sku": "DEMO-SWEATER-M",
            "product_id": "1142_2334_200",
            "size": "M",
            "stock_quantity": 8,
        },
        "orders": {
            "order_id": 1001,
            "customer_id": 1,
            "status": "paid",
            "created_at": datetime(2026, 10, 1, 10, tzinfo=UTC),
        },
        "order_items": {
            "order_id": 1001,
            "sku": "DEMO-SWEATER-M",
            "quantity": 1,
            "unit_price": Decimal("49.95"),
        },
    }
    for name, sample in expected.items():
        assert tables[name][0].values == sample
        for row in tables[name]:
            assert row.values.keys() == sample.keys()
            for field, value in sample.items():
                assert type(row.values[field]) is type(value)
    assert tables["products"][3].values["is_active"] is False
    assert tables["inventory"][1].values["stock_quantity"] == 0
    assert result.review.total_amount == Decimal("244.75")
    assert result.review.revenue == Decimal("99.85")


@allure.title("Normalize email, identifiers and time zones without changing source values")
def test_normalization():
    batch = read_batch(VALID)
    batch["customers.csv"][0].values.update(customer_id=" 001 ", email=" ALEX@Example.TEST ")
    batch["orders.json"][0].values.update(
        created_at="2026-10-01T00:30:00.123456+03:00", status=" paid "
    )
    batch["products.csv"][3].values.update(product_id=" 00Ab ", is_active=" false ")
    batch["inventory.csv"][4].values.update(product_id="00Ab", sku=" 00Sku ")
    original = deepcopy(batch)
    tables = prepare_core(batch).tables
    assert tables["customers"][0].values == {"customer_id": 1, "email": "alex@example.test"}
    order = tables["orders"][0].values
    assert order["status"] == "paid"
    assert order["created_at"] == datetime(2026, 9, 30, 21, 30, 0, 123456, tzinfo=UTC)
    assert order["created_at"].tzinfo is UTC
    assert tables["products"][3].values["product_id"] == "00Ab"
    assert tables["products"][3].values["is_active"] is False
    assert tables["inventory"][4].values["sku"] == "00Sku"
    assert batch == original


@allure.title("TC-18 | A catalog price change leaves paid revenue unchanged")
def test_catalog_price():
    batch = read_batch(VALID)
    batch["products.csv"][0].values["price"] = "79.95"
    result = prepare_core(batch)
    assert result.tables["products"][0].values["price"] == Decimal("79.95")
    assert result.tables["order_items"][0].values["unit_price"] == Decimal("49.95")
    assert result.review.revenue == Decimal("99.85")


@allure.title("Six empty sources yield six empty target tables")
def test_empty():
    result = prepare_core({name: [] for name in FIELDS})
    assert len(result.tables) == 6
    assert not any(result.tables.values())
    assert result.review.total_amount == result.review.revenue == Decimal("0.00")


@pytest.mark.negative
@allure.title("TC-02 | A structural error stops extraction before transformation")
def test_structure(tmp_path):
    delivery = copytree(VALID, tmp_path / "delivery")
    copyfile(SAMPLES / "invalid" / "TC-02" / "orders.json", delivery / "orders.json")
    with pytest.raises(SourceError):
        read_batch(delivery)


@pytest.mark.negative
@pytest.mark.parametrize(
    ("case", "excluded"),
    [
        ("TC-03", {"orders": [2], "order_items": [3]}),
        ("TC-04", {"customers": [3]}),
        ("TC-05", {"orders": [1], "order_items": [1, 2]}),
        ("TC-06", {"products": [4], "inventory": [5]}),
        ("TC-07", {"inventory": [2]}),
        ("TC-08", {"customers": [2, 3], "orders": [2], "order_items": [3]}),
        ("TC-09", {"inventory": [1, 2], "orders": [1], "order_items": [1, 2]}),
        ("TC-10", {"order_items": [5]}),
        ("TC-11", {"orders": [2]}),
        ("TC-12", {"orders": [1], "order_items": [1, 2]}),
        ("TC-13", {"orders": [3], "order_items": [4]}),
        ("TC-14", {"orders": [1], "order_items": [1, 2]}),
        ("TC-19", {"orders": [1], "order_items": [1, 2, 5]}),
    ],
)
@allure.title("{case} | Preserve exactly the accepted source identities in each table")
def test_partition(tmp_path, case, excluded):
    delivery = copytree(VALID, tmp_path / "delivery")
    for change in (SAMPLES / "invalid" / case).iterdir():
        copyfile(change, delivery / change.name)
    batch = read_batch(delivery)
    original = deepcopy(batch)
    result = prepare_core(batch)
    assert batch == original
    rejected = set()
    for filename, rows in batch.items():
        table = filename.split(".")[0]
        numbers = excluded.get(table, [])
        rejected.update((filename, n) for n in numbers)
        assert [(r.source_file, r.record_number) for r in result.tables[table]] == [
            (filename, r.record_number) for r in rows if r.record_number not in numbers
        ]
    assert result.review.rejected_records == rejected
    if case == "TC-14":
        assert [r.values["order_id"] for r in result.tables["orders"]] == [1002, 1003]
        assert [r.values["order_id"] for r in result.tables["order_items"]] == [1002, 1003]
        assert result.review.total_amount == Decimal("144.90")
        assert result.review.revenue == Decimal("0.00")
