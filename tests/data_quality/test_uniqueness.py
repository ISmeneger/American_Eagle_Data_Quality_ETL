"""Verify DQ-005 grouping, source identity, normalization and reporting."""

import json
from copy import deepcopy
from pathlib import Path
from shutil import copyfile, copytree

import allure
import pytest

from ae_etl.extract.reader import SourceRecord, read_batch
from ae_etl.validation.uniqueness import DuplicateKey, validate_uniqueness

pytestmark = [
    pytest.mark.unit,
    pytest.mark.dq,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("Data uniqueness"),
    allure.story("DQ-005 | Business keys"),
    allure.severity(allure.severity_level.CRITICAL),
]

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "samples"
VALID = SAMPLES / "valid"


@pytest.fixture
def batch():
    return read_batch(VALID)


@allure.title("DQ-005 | Check six files without modifying the 24 source records")
def test_control(batch):
    original = deepcopy(batch)
    results = validate_uniqueness(batch)
    assert results.keys() == batch.keys()
    for name, result in results.items():
        assert result.rule_code == "DQ-005"
        assert result.source_file == name
        assert result.checked_count == len(batch[name])
        assert result.failed_count == 0
        assert result.violations == ()
    assert sum(r.checked_count for r in results.values()) == 24
    assert original == batch


@pytest.mark.parametrize("case", [f"TC-{i:02}" for i in (*range(3, 15), 19)])
@allure.title("DQ-005 | Check only direct duplicate violations in {case}")
def test_delivery(case, tmp_path):
    folder = copytree(VALID, tmp_path / "delivery")
    (source,) = (SAMPLES / "invalid" / case).iterdir()
    copyfile(source, folder / source.name)
    batch = read_batch(folder)
    original = deepcopy(batch)
    results = validate_uniqueness(batch)
    expected = {
        "TC-08": [("customers.csv", i, "email") for i in (2, 3)],
        "TC-09": [("inventory.csv", i, "product_id, size") for i in (1, 2)],
        "TC-19": [("order_items.json", i, "order_id, sku") for i in (1, 5)],
    }.get(case, [])
    actual = [
        (name, v.record_number, v.field_name)
        for name, result in results.items()
        for v in result.violations
    ]
    allure.attach(
        json.dumps({"expected": expected, "actual": actual}, indent=2),
        name="Duplicate record numbers and fields",
        attachment_type=allure.attachment_type.JSON,
    )
    assert actual == expected
    assert sum(r.failed_count for r in results.values()) == len(expected)
    assert batch == original


@pytest.mark.negative
@pytest.mark.parametrize(
    "name,fields",
    [
        ("customers.csv", ("customer_id",)),
        ("customers.csv", ("email",)),
        ("categories.csv", ("category_id",)),
        ("categories.csv", ("name",)),
        ("products.csv", ("product_id",)),
        ("inventory.csv", ("sku",)),
        ("inventory.csv", ("product_id", "size")),
        ("orders.json", ("order_id",)),
        ("order_items.json", ("order_id", "sku")),
    ],
)
@allure.title("DQ-005 | Reject every member of a three-row group in {name} / {fields}")
def test_every_key(batch, name, fields):
    rows = batch[name]
    for row in rows[1:3]:
        for field in fields:
            row.values[field] = rows[0].values[field]
    result = validate_uniqueness(batch)[name]
    assert result.violations == tuple(DuplicateKey(i, fields) for i in (1, 2, 3))
    assert result.failed_count == 3


@pytest.mark.negative
@allure.title("DQ-005 | Four reasons, two failed customers, original record numbers")
def test_overlapping_keys(batch):
    name = "customers.csv"
    batch[name] = [
        SourceRecord(name, 12, {"customer_id": " 001 ", "email": " A@EXAMPLE.TEST "}),
        SourceRecord(name, 7, {"customer_id": "1", "email": "a@example.test"}),
    ]
    result = validate_uniqueness(batch)[name]
    assert result.checked_count == result.failed_count == 2
    assert result.violations == tuple(
        DuplicateKey(i, (field,)) for i in (7, 12) for field in ("customer_id", "email")
    )
    assert "example.test" not in repr(result)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        " ",
        "NULL",
        "x@a..b",
        "a" * 114 + "@b.test",
        "0",
        "-1",
        "1.0",
        "2147483648",
        "9" * 5000,
        [],
        {},
    ],
    ids=[
        "null",
        "empty",
        "blank",
        "literal",
        "bad-domain",
        "long",
        "zero",
        "negative",
        "decimal",
        "overflow",
        "huge",
        "list",
        "object",
    ],
)
@allure.title("DQ-005 | Skip unusable customer keys without producing false duplicates")
def test_no_usable_keys(batch, value):
    name = "customers.csv"
    for row in batch[name]:
        row.values.update(customer_id=value, email=value)
    result = validate_uniqueness(batch)[name]
    assert result.checked_count == result.failed_count == 0
    assert result.violations == ()


@pytest.mark.parametrize("value", [True, False, 1.0, "1", 0, -1, 2147483648, None, [], {}])
@allure.title("DQ-005 | JSON order IDs must be positive integers")
def test_invalid_order_id(batch, value):
    name = "orders.json"
    for row, key in zip(batch[name], (1, value, value), strict=True):
        row.values["order_id"] = key
    result = validate_uniqueness(batch)[name]
    assert result.checked_count == 1
    assert result.failed_count == 0


@allure.title("DQ-005 | Keep independent keys eligible when another field is missing")
def test_other_errors(batch):
    name = "customers.csv"
    for row in batch[name][:2]:
        row.values.update(customer_id="2147483647", email=None)
    result = validate_uniqueness(batch)[name]
    assert result.checked_count == 3
    assert result.violations == (
        DuplicateKey(1, ("customer_id",)),
        DuplicateKey(2, ("customer_id",)),
    )


@pytest.mark.parametrize(
    "name,field",
    [("products.csv", "product_id"), ("categories.csv", "name"), ("inventory.csv", "sku")],
)
@allure.title("DQ-005 | Preserve case and leading zeroes in {name} / {field}")
def test_text_keys(batch, name, field):
    for row, token in zip(batch[name][:3], ("01A", "1A", "01a"), strict=True):
        row.values[field] = token
    assert validate_uniqueness(batch)[name].failed_count == 0
    batch[name][1].values[field] = " 01A\t"
    assert validate_uniqueness(batch)[name].failed_count == 2


@allure.title("DQ-005 | Reuse a SKU across orders and skip incomplete pairs")
def test_composite_keys(batch):
    name = "order_items.json"
    for row, token in zip(batch[name], ("SKU", " ", " SKU ", None), strict=True):
        row.values["sku"] = token
    result = validate_uniqueness(batch)[name]
    assert result.checked_count == 2
    assert result.failed_count == 0


@allure.title("DQ-005 | Empty delivery retains all file summaries")
def test_empty(batch):
    results = validate_uniqueness({name: [] for name in batch})
    assert results.keys() == batch.keys()
    assert all(r.checked_count == r.failed_count == 0 for r in results.values())


@pytest.mark.parametrize("defect", ["file", "field", "identity"])
@allure.title("DQ-005 | Reject malformed input: {defect}")
def test_bad_structure(batch, defect):
    if defect == "file":
        del batch["inventory.csv"]
    elif defect == "field":
        del batch["inventory.csv"][0].values["sku"]
    else:
        batch["inventory.csv"].append(batch["inventory.csv"][0])
    with pytest.raises(
        ValueError,
        match={
            "file": "six source files",
            "field": "unexpected fields",
            "identity": "record identity",
        }[defect],
    ):
        validate_uniqueness(batch)
