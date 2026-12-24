"""Check DQ-002 independently of type, range and order-level rules."""

import json
from copy import deepcopy
from pathlib import Path
from shutil import copyfile, copytree

import allure
import pytest

from ae_etl.extract.reader import SourceError, SourceRecord, read_batch
from ae_etl.validation.required_fields import MissingField, validate_required_fields

pytestmark = [
    pytest.mark.unit,
    pytest.mark.dq,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("Data completeness"),
    allure.story("DQ-002 | Required source fields"),
    allure.severity(allure.severity_level.CRITICAL),
]

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "samples"
VALID = SAMPLES / "valid"
# Independent expectations from SOURCE_DATA_CONTRACT.md.
CONTRACT = {
    "customers.csv": (3, "customer_id email"),
    "categories.csv": (3, "category_id name"),
    "products.csv": (5, "product_id category_id name price is_active"),
    "inventory.csv": (6, "sku product_id size stock_quantity"),
    "orders.json": (3, "order_id customer_id status created_at declared_total"),
    "order_items.json": (4, "order_id sku quantity unit_price"),
}


@allure.title("DQ-002 | Verify 24 complete records and preserve the input")
def test_valid_batch():
    batch = read_batch(VALID)
    original = deepcopy(batch)
    results = validate_required_fields(batch)
    assert batch == original
    assert results.keys() == CONTRACT.keys()
    for name, (count, _) in CONTRACT.items():
        result = results[name]
        assert result.source_file == name
        assert result.rule_code == "DQ-002"
        assert result.checked_count == count
        assert result.failed_count == 0
        assert result.violations == ()


@pytest.mark.negative
@pytest.mark.parametrize(
    "name,field",
    [(name, field) for name, (_, fields) in CONTRACT.items() for field in fields.split()],
)
@allure.title("DQ-002 | Detect missing {name} / {field}")
def test_each_required_field(name, field):
    batch = read_batch(VALID)
    batch[name][1].values[field] = None if name.endswith(".json") else " \t "
    result = validate_required_fields(batch)[name]
    assert result.violations == (MissingField(2, field),)
    assert result.failed_count == 1
    assert result.checked_count == CONTRACT[name][0]


@pytest.mark.parametrize("case", [f"TC-{i:02}" for i in (*range(2, 15), 19)])
@allure.title("DQ-002 | Isolate completeness in {case}")
def test_negative_delivery(case, tmp_path):
    directory = copytree(VALID, tmp_path / "delivery")
    (source,) = (SAMPLES / "invalid" / case).iterdir()
    copyfile(source, directory / source.name)
    if case == "TC-02":
        with pytest.raises(SourceError, match="missing=.*status"):
            read_batch(directory)
        return
    batch = read_batch(directory)
    results = validate_required_fields(batch)
    actual = [
        (name, issue.record_number, issue.field_name)
        for name, result in results.items()
        for issue in result.violations
    ]
    expected = {
        "TC-03": [("orders.json", 2, "status")],
        "TC-04": [("customers.csv", 3, "email")],
    }.get(case, [])
    allure.attach(
        json.dumps({"expected": expected, "actual": actual}, indent=2),
        name="Missing fields",
        attachment_type=allure.attachment_type.JSON,
    )
    assert actual == expected
    assert sum(r.failed_count for r in results.values()) == len(expected)
    assert {name: r.checked_count for name, r in results.items()} == {
        name: len(rows) for name, rows in batch.items()
    }


@allure.title("DQ-002 | Count two failed records with three independent reasons")
@pytest.mark.negative
def test_multiple_reasons():
    batch = read_batch(VALID)
    name = "customers.csv"
    batch[name] = [
        SourceRecord(name, 12, {"customer_id": "", "email": "  "}),
        SourceRecord(name, 7, {"customer_id": "4", "email": "\u00a0"}),
    ]
    result = validate_required_fields(batch)[name]
    assert result.checked_count == result.failed_count == 2
    assert len(result.violations) == 3
    assert set(result.violations) == {
        MissingField(12, "customer_id"),
        MissingField(12, "email"),
        MissingField(7, "email"),
    }


@allure.title("DQ-002 | Keep literal NULL, zero, false and invalid nonblank values")
def test_present_values():
    batch = read_batch(VALID)
    batch["products.csv"][0].values.update(name="NULL", price="-1.00", is_active="false")
    batch["order_items.json"][0].values.update(quantity=0, sku=False)
    batch["orders.json"][0].values.update(status=[], created_at={})
    assert all(not result.violations for result in validate_required_fields(batch).values())


@allure.title("DQ-002 | Keep all six file results for empty inputs")
def test_empty_files():
    results = validate_required_fields({name: [] for name in CONTRACT})
    assert results.keys() == CONTRACT.keys()
    for result in results.values():
        assert result.checked_count == result.failed_count == 0
        assert result.violations == ()


@pytest.mark.negative
@pytest.mark.parametrize("defect", ["file", "field", "duplicate"])
@allure.title("DQ-002 | Reject malformed input before counting missing values: {defect}")
def test_invalid_structure(defect):
    batch = read_batch(VALID)
    if defect == "file":
        del batch["orders.json"]
    elif defect == "field":
        del batch["orders.json"][0].values["status"]
    else:
        batch["orders.json"].append(batch["orders.json"][0])
    with pytest.raises(
        ValueError,
        match={
            "file": "six source files",
            "field": "unexpected fields",
            "duplicate": "record identity",
        }[defect],
    ):
        validate_required_fields(batch)
