"""Contract and boundary checks for DQ-003 and DQ-004."""

import json
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from shutil import copyfile, copytree

import allure
import pytest

from ae_etl.extract.reader import SourceRecord, read_batch
from ae_etl.validation.validity import validate_validity

pytestmark = [
    pytest.mark.dq,
    pytest.mark.unit,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("Data validity"),
    allure.story("DQ-003 / DQ-004 | Formats and allowed values"),
    allure.severity(allure.severity_level.CRITICAL),
]

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "samples"
VALID = SAMPLES / "valid"
FMT, RANGE = "DQ-003", "DQ-004"


@pytest.fixture
def batch():
    return read_batch(VALID)


def violations(results):
    return [
        (name, code, v.record_number, v.field_name)
        for name, rules in results.items()
        for code, result in rules.items()
        for v in result.violations
    ]


def check(batch, name, field, value, expected):
    batch[name][0].values[field] = value
    actual = violations(validate_validity(batch))
    assert actual == ([(name, expected, 1, field)] if expected else [])


@allure.title("Verify 24 unchanged control records for each rule")
def test_valid(batch):
    original = deepcopy(batch)
    results = validate_validity(batch)
    assert results.keys() == batch.keys()
    for name, rules in results.items():
        assert set(rules) == {FMT, RANGE}
        for code, result in rules.items():
            assert (result.source_file, result.rule_code) == (name, code)
            assert result.checked_count == len(batch[name])
            assert result.failed_count == 0
    assert original == batch


@pytest.mark.parametrize("case", [f"TC-{i:02}" for i in (*range(3, 15), 19)])
@allure.title("Check direct format and domain violations in {case}")
def test_delivery(case, tmp_path):
    directory = copytree(VALID, tmp_path / "delivery")
    (source,) = (SAMPLES / "invalid" / case).iterdir()
    copyfile(source, directory / source.name)
    batch = read_batch(directory)
    before = deepcopy(batch)
    results = validate_validity(batch)
    expected = {
        "TC-05": [("order_items.json", FMT, 2, "quantity")],
        "TC-06": [("products.csv", FMT, 4, "price")],
        "TC-07": [("inventory.csv", RANGE, 2, "stock_quantity")],
        "TC-14": [
            ("order_items.json", RANGE, 2, "quantity"),
            ("order_items.json", RANGE, 2, "unit_price"),
        ],
    }.get(case, [])
    actual = violations(results)
    allure.attach(
        json.dumps({"expected": expected, "actual": actual}, indent=2),
        name="Rule, source record and field",
        attachment_type=allure.attachment_type.JSON,
    )
    assert actual == expected
    assert sum(r.failed_count for rules in results.values() for r in rules.values()) == int(
        bool(expected)
    )
    assert before == batch


@pytest.mark.parametrize(
    "name,field",
    [
        ("customers.csv", "customer_id"),
        ("categories.csv", "category_id"),
        ("products.csv", "category_id"),
        ("inventory.csv", "stock_quantity"),
        ("orders.json", "customer_id"),
        ("orders.json", "order_id"),
        ("order_items.json", "order_id"),
        ("order_items.json", "quantity"),
    ],
)
@allure.title("Check integer limits and strict input types for {name} / {field}")
def test_integer(batch, name, field):
    minimum = 0 if field == "stock_quantity" else 1
    for value, expected in [
        (minimum - 1, RANGE),
        (minimum, None),
        (2147483647, None),
        (2147483648, RANGE),
    ]:
        check(batch, name, field, str(value) if name.endswith(".csv") else value, expected)
    for wrong in [True, False, 1.0, Decimal("1.0"), {}, [], "1" if name.endswith(".json") else 1]:
        check(batch, name, field, wrong, FMT)


@pytest.mark.parametrize(
    "name,field",
    [
        ("products.csv", "price"),
        ("order_items.json", "unit_price"),
        ("orders.json", "declared_total"),
    ],
)
@pytest.mark.parametrize(
    "value,expected",
    [
        ("0.00", None),
        (" 24.95 ", None),
        ("99999999.99", None),
        ("-0.01", RANGE),
        ("-1.001", FMT),
        ("1.2", FMT),
        ("1", FMT),
        ("1e2", FMT),
        ("1,00", FMT),
        ("NaN", FMT),
        ("1.000", FMT),
        (1, FMT),
        (Decimal("1.00"), FMT),
        (True, FMT),
    ],
)
def test_money(batch, name, field, value, expected):
    # Distinguish values such as "1" and 1 in Allure history.
    value_type = type(value).__name__
    allure.dynamic.parameter("value_type", value_type)
    allure.dynamic.title(f"Check USD syntax and sign for {field} / {value_type} {value!r}")
    check(batch, name, field, value, expected)


@allure.title("Apply the unit price limit only to prices")
def test_total(batch):
    check(batch, "orders.json", "declared_total", "100000000.00", None)
    check(batch, "products.csv", "price", "100000000.00", RANGE)
    batch["products.csv"][0].values["price"] = "1.00"
    check(batch, "order_items.json", "unit_price", "100000000.00", RANGE)


@pytest.mark.parametrize(
    "timestamp,expected",
    [
        ("2024-02-29T00:00:00Z", None),
        ("2026-10-02T01:00:00+03:00", None),
        ("2026-01-01T00:01:02.123456-05:30", None),
        ("2026-02-29T10:00:00Z", FMT),
        ("2026-10-01T10:00:00", FMT),
        ("2026-10-01", FMT),
        ("2026-10-01T24:00:00Z", FMT),
        ("2026-10-01T10:00:00+03:60", FMT),
        ("2026-10-01T10:00:00+24:00", FMT),
        ("0001-01-01T00:00:00+01:00", FMT),
    ],
)
@allure.title("Check calendar and explicit time zone / {timestamp}")
def test_timestamp(batch, timestamp, expected):
    check(batch, "orders.json", "created_at", timestamp, expected)


@pytest.mark.parametrize(
    "name,field,limit",
    [
        ("customers.csv", "email", 120),
        ("categories.csv", "name", 80),
        ("products.csv", "name", 160),
        ("products.csv", "product_id", 40),
        ("inventory.csv", "product_id", 40),
        ("inventory.csv", "sku", 32),
        ("order_items.json", "sku", 32),
        ("inventory.csv", "size", 12),
        ("orders.json", "status", 20),
    ],
)
@allure.title("Check normalized character limits for {name} / {field}")
def test_length(batch, name, field, limit):
    suffix = "@a.test" if field == "email" else ""
    token = "x" * (limit - len(suffix)) + suffix
    check(batch, name, field, " " + token + " ", RANGE if field == "status" else None)
    check(batch, name, field, "x" + token, FMT)


@pytest.mark.parametrize(
    "name,field,value,expected",
    [
        ("customers.csv", "email", " USER@EXAMPLE.TEST ", None),
        ("customers.csv", "email", "a@b..test", FMT),
        ("customers.csv", "email", "a@@b.test", FMT),
        ("customers.csv", "email", "a b@c.test", FMT),
        ("customers.csv", "email", "a@localhost", FMT),
        ("customers.csv", "customer_id", "00001", None),
        ("customers.csv", "customer_id", "1.0", FMT),
        ("customers.csv", "customer_id", "9" * 5000, RANGE),
        ("inventory.csv", "size", "32", None),
        ("products.csv", "is_active", "TRUE", RANGE),
        ("products.csv", "is_active", "false", None),
        ("products.csv", "is_active", "1", RANGE),
        ("orders.json", "status", "PAID", RANGE),
        ("orders.json", "status", " paid ", None),
        ("orders.json", "status", "NULL", RANGE),
        ("order_items.json", "sku", 123, FMT),
    ],
    ids=[
        "trim-email",
        "domain",
        "double-at",
        "space",
        "dot",
        "leading-zeros",
        "fraction",
        "oversize",
        "text-size",
        "case",
        "inactive",
        "number",
        "status-case",
        "trim-status",
        "literal-null",
        "sku-type",
    ],
)
@allure.title("Verify field-specific contract for {name} / {field}")
def test_contract(batch, name, field, value, expected):
    check(batch, name, field, value, expected)


@allure.title("Keep DQ-002 separate and count records only for applicable checks")
def test_eligibility(batch):
    name = "customers.csv"
    batch[name] = [
        SourceRecord(name, 9, {"customer_id": "  ", "email": None}),
        SourceRecord(name, 5, {"customer_id": "abc", "email": "invalid"}),
        SourceRecord(name, 12, {"customer_id": "-1", "email": "private-address"}),
    ]
    result = validate_validity(batch)[name]
    assert (result[FMT].checked_count, result[FMT].failed_count) == (2, 2)
    assert (result[RANGE].checked_count, result[RANGE].failed_count) == (1, 1)
    assert [v.record_number for v in result[FMT].violations] == [5, 5, 12]
    assert result[RANGE].violations[0].record_number == 12
    assert "private-address" not in repr(result)


@allure.title("Keep zero counts for six empty files")
def test_empty(batch):
    summaries = validate_validity({name: [] for name in batch})
    assert len(summaries) == 6
    assert all(
        r.checked_count == r.failed_count == 0
        for rules in summaries.values()
        for r in rules.values()
    )


@pytest.mark.negative
@pytest.mark.parametrize("defect", ["file", "field", "identity"])
@allure.title("Reject malformed input before validation / {defect}")
def test_structure(batch, defect):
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
            "identity": "record identity",
        }[defect],
    ):
        validate_validity(batch)
