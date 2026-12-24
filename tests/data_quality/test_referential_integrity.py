"""Check DQ-006 separately from order-level propagation (DQ-007)."""

import json
from copy import deepcopy
from pathlib import Path
from shutil import copyfile, copytree

import allure
import pytest

from ae_etl.extract.reader import SourceRecord, read_batch
from ae_etl.validation.referential_integrity import validate_references

pytestmark = [
    pytest.mark.unit,
    pytest.mark.dq,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("Referential integrity"),
    allure.story("DQ-006 | Batch foreign keys"),
    allure.severity(allure.severity_level.CRITICAL),
]
SAMPLES = Path(__file__).resolve().parents[2] / "data" / "samples"
PRODUCTS, STOCK, ORDERS, ITEMS = "products.csv", "inventory.csv", "orders.json", "order_items.json"
CUSTOMERS, CATEGORIES = "customers.csv", "categories.csv"


@pytest.fixture
def batch():
    return read_batch(SAMPLES / "valid")


def issues(results):
    return [
        (name, v.record_number, v.field_name) for name, r in results.items() for v in r.violations
    ]


@allure.title("Resolve 22 references in 18 records without changing the batch")
def test_control(batch):
    before = deepcopy(batch)
    results = validate_references(batch)
    assert results.keys() == {PRODUCTS, STOCK, ORDERS, ITEMS}
    for name, count in [(PRODUCTS, 5), (STOCK, 6), (ORDERS, 3), (ITEMS, 4)]:
        result = results[name]
        assert (result.source_file, result.rule_code) == (name, "DQ-006")
        assert result.checked_count == count
        assert result.failed_count == 0
        assert result.violations == ()
    assert batch == before


@pytest.mark.parametrize("case", [f"TC-{i:02}" for i in (*range(3, 15), 19)])
@allure.title("Check all direct and inherited reference failures in {case}")
def test_delivery(case, tmp_path):
    delivery = copytree(SAMPLES / "valid", tmp_path / "delivery")
    (source,) = (SAMPLES / "invalid" / case).iterdir()
    copyfile(source, delivery / source.name)
    batch = read_batch(delivery)
    expected = {
        "TC-06": [(STOCK, 5, "product_id")],
        "TC-07": [],
        "TC-08": [(ORDERS, 2, "customer_id")],
        "TC-09": [(ITEMS, 1, "sku")],
        "TC-10": [(ITEMS, 5, "order_id")],
    }.get(case, [])
    results = validate_references(batch)
    actual = issues(results)
    allure.attach(
        json.dumps({"expected": expected, "actual": actual}, indent=2),
        name="File, record and foreign key",
        attachment_type=allure.attachment_type.JSON,
    )
    assert actual == expected
    assert sum(r.failed_count for r in results.values()) == len(expected)


@pytest.mark.negative
@pytest.mark.parametrize(
    "child,field,parent,value",
    [
        (PRODUCTS, "category_id", CATEGORIES, "999"),
        (STOCK, "product_id", PRODUCTS, "unknown"),
        (ORDERS, "customer_id", CUSTOMERS, 999),
        (ITEMS, "order_id", ORDERS, 9999),
        (ITEMS, "sku", STOCK, "unknown"),
    ],
)
@allure.title("Detect missing parent {parent} for {child} / {field}")
def test_missing(batch, child, field, parent, value):
    batch[child][0].values[field] = value
    (issue,) = validate_references(batch)[child].violations
    assert (issue.record_number, issue.field_name, issue.parent_file) == (1, field, parent)
    assert issue.reason == "Parent record missing"


@pytest.mark.negative
@pytest.mark.parametrize(
    "parent,child,field",
    [
        (CATEGORIES, PRODUCTS, "category_id"),
        (PRODUCTS, STOCK, "product_id"),
        (CUSTOMERS, ORDERS, "customer_id"),
        (ORDERS, ITEMS, "order_id"),
        (STOCK, ITEMS, "sku"),
    ],
)
@allure.title("Detect ambiguous {parent} even when one parent is independently invalid")
def test_duplicate_parent(batch, parent, child, field):
    original = batch[parent][0]
    values = original.values.copy()
    other = next(k for k in values if k != field)
    values[other] = None
    batch[parent].append(SourceRecord(parent, 50, values))
    results = validate_references(batch)
    expected = [
        r.record_number for r in batch[child] if str(r.values[field]) == str(original.values[field])
    ]
    assert expected
    assert [(v.record_number, v.field_name, v.reason) for v in results[child].violations] == [
        (n, field, "Ambiguous parent key") for n in expected
    ]


@pytest.mark.negative
@allure.title("Propagate a rejected category through products and inventory to order items")
def test_catalogue_cascade(batch):
    batch[CATEGORIES][0].values["name"] = " "
    results = validate_references(dict(reversed(list(batch.items()))))
    assert issues(results) == [
        (PRODUCTS, 1, "category_id"),
        (PRODUCTS, 4, "category_id"),
        (STOCK, 1, "product_id"),
        (STOCK, 2, "product_id"),
        (STOCK, 5, "product_id"),
        (ITEMS, 1, "sku"),
    ]
    assert all(v.reason == "Parent record rejected" for r in results.values() for v in r.violations)


@pytest.mark.negative
@allure.title("Report two broken links on one line and defer order rejection to DQ-007")
def test_two_links(batch):
    batch[ITEMS][0] = SourceRecord(
        ITEMS, 42, dict(batch[ITEMS][0].values, order_id=9999, sku="UNKNOWN")
    )
    result = validate_references(batch)[ITEMS]
    assert result.checked_count == 4 and result.failed_count == 1
    assert [(v.record_number, v.field_name) for v in result.violations] == [
        (42, "order_id"),
        (42, "sku"),
    ]


@pytest.mark.parametrize("bad_id", [None, True, "1", [], {}, 0, 1.0, 2147483648])
@allure.title("Skip invalid link components and still evaluate a usable SKU")
def test_skip_unusable(batch, bad_id):
    batch[ITEMS][0].values.update(order_id=bad_id, sku=" ")
    batch[ITEMS][1].values.update(order_id=bad_id, sku="missing")
    results = validate_references(batch)
    assert results[ITEMS].checked_count == 3
    assert issues(results) == [(ITEMS, 2, "sku")]


@pytest.mark.parametrize("bad_key", [None, {}, [], False, "0", " ", "1.2"])
@allure.title("Ignore malformed parent IDs when resolving valid child keys")
def test_parent_format(batch, bad_key):
    batch[CUSTOMERS][0].values["customer_id"] = bad_key
    assert issues(validate_references(batch)) == [
        (ORDERS, 1, "customer_id"),
        (ORDERS, 3, "customer_id"),
    ]


@allure.title("Normalize numeric IDs while preserving text case and leading zeroes")
def test_normalization(batch):
    batch[CUSTOMERS][0].values["customer_id"] = " 0001 "
    batch[PRODUCTS][0].values["category_id"] = " 001 "
    batch[STOCK][0].values["sku"] = " 001a "
    batch[ITEMS][0].values["sku"] = "001a"
    assert not issues(validate_references(batch))
    for token in ("1a", "001A"):
        batch[ITEMS][0].values["sku"] = token
        assert issues(validate_references(batch)) == [(ITEMS, 1, "sku")]


@allure.title("Historical purchases can reference inactive products with zero stock")
def test_history(batch):
    batch[ITEMS][0].values["sku"] = "DEMO-HOODIE-M"
    assert not issues(validate_references(batch))


@allure.title("No parent leakage between deliveries")
def test_isolation(batch):
    assert not issues(validate_references(batch))
    batch[ORDERS] = []
    assert validate_references(batch)[ITEMS].failed_count == 4
    results = validate_references({name: [] for name in batch})
    assert len(results) == 4
    assert all(r.checked_count == r.failed_count == 0 for r in results.values())
