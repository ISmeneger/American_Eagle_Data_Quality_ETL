"""Check DQ-007 decisions, earlier reasons and order eligibility for DQ-008."""

import json
from copy import deepcopy
from pathlib import Path
from shutil import copyfile, copytree

import allure
import pytest

from ae_etl.extract.reader import SourceRecord, read_batch
from ae_etl.validation.order_integrity import review_orders, validate_order_integrity

pytestmark = [
    pytest.mark.unit,
    pytest.mark.dq,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("Order integrity"),
    allure.story("DQ-007 | Complete order groups"),
    allure.severity(allure.severity_level.CRITICAL),
]

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "samples"
ORDERS = "orders.json"
ITEMS = "order_items.json"


@pytest.fixture
def batch():
    return read_batch(SAMPLES / "valid")


def numbers(result):
    assert result.failed_count == len(result.violations) <= result.checked_count
    assert result.rule_code == "DQ-007"
    assert all(v.field_name is None for v in result.violations)
    return [v.record_number for v in result.violations]


@allure.title("TC-01 | Check three complete orders and four items")
def test_control(batch):
    original = deepcopy(batch)
    results = validate_order_integrity(batch)
    assert results.keys() == {ORDERS, ITEMS}
    for name, count in [(ORDERS, 3), (ITEMS, 4)]:
        assert results[name].source_file == name
        assert results[name].checked_count == count
        assert numbers(results[name]) == []
    assert batch == original


@pytest.mark.parametrize(
    "case,headers,lines,excluded,total_rejected",
    [
        ("TC-03", [], [3], [1002], 2),
        ("TC-04", [], [], [], 1),
        ("TC-05", [1], [1], [1001], 3),
        ("TC-06", [], [], [], 2),
        ("TC-07", [], [], [], 1),
        ("TC-08", [], [3], [1002], 4),
        ("TC-09", [1], [2], [1001], 5),
        ("TC-10", [], [], [], 1),
        ("TC-11", [2], [], [1002], 1),
        # Amount mismatches remain eligible for DQ-008.
        ("TC-12", [], [], [], 0),
        ("TC-13", [], [], [], 0),
        ("TC-14", [1], [1], [1001], 3),
        ("TC-19", [1], [2], [1001], 4),
    ],
)
@allure.title("{case} | Verify DQ-007 propagation and previous rule evidence")
def test_cases(case, headers, lines, excluded, total_rejected, tmp_path):
    delivery = copytree(SAMPLES / "valid", tmp_path / "delivery")
    (source,) = (SAMPLES / "invalid" / case).iterdir()
    copyfile(source, delivery / source.name)
    data = read_batch(delivery)
    original = deepcopy(data)
    review = review_orders(data)
    actual = [numbers(review.results[name]) for name in (ORDERS, ITEMS)]
    rejected = {
        (name, v.record_number)
        for name, rules in review.prior.items()
        for result in rules.values()
        for v in result.violations
    }
    rejected.update(
        (name, v.record_number) for name, r in review.results.items() for v in r.violations
    )
    allure.attach(
        json.dumps(
            {
                "expected": [headers, lines],
                "actual": actual,
                "rejected_through_DQ007": sorted(rejected),
            },
            indent=2,
        ),
        name="Header and item record numbers",
        attachment_type=allure.attachment_type.JSON,
    )
    assert actual == [headers, lines]
    assert set(review.candidates) == {1001, 1002, 1003} - set(excluded)
    assert len(rejected) == total_rejected
    assert data == original


@pytest.mark.negative
@allure.title("Retain all direct reasons and reject only the remaining sibling")
def test_prior_reasons(batch):
    batch[ITEMS][1].values.update(quantity=0, unit_price="-1.00", sku="UNKNOWN")
    review = review_orders(batch)
    assert [v.field_name for v in review.prior[ITEMS]["DQ-004"].violations] == [
        "quantity",
        "unit_price",
    ]
    assert review.prior[ITEMS]["DQ-006"].failed_count == 1
    assert numbers(review.results[ITEMS]) == [1]
    assert numbers(review.results[ORDERS]) == [1]


@pytest.mark.parametrize("status", ["paid", "placed", "cancelled"])
@allure.title("Reject orders without lines regardless of status / {status}")
def test_empty_items(batch, status):
    batch[ORDERS][0].values["status"] = status
    batch[ITEMS] = []
    review = review_orders(batch)
    assert not review.candidates
    assert numbers(review.results[ORDERS]) == [1, 2, 3]
    assert review.results[ITEMS].checked_count == 0


@allure.title("All orphan items belong to DQ-006")
def test_missing_headers(batch):
    batch[ORDERS] = []
    review = review_orders(batch)
    assert review.prior[ITEMS]["DQ-006"].failed_count == 4
    assert all(result.checked_count == 0 for result in review.results.values())
    assert not review.candidates


@allure.title("Ambiguous headers stay with DQ-005 and DQ-006")
def test_duplicate_header(batch):
    batch[ORDERS].append(SourceRecord(ORDERS, 19, batch[ORDERS][0].values.copy()))
    review = review_orders(batch)
    assert review.prior[ORDERS]["DQ-005"].failed_count == 2
    assert review.prior[ITEMS]["DQ-006"].failed_count == 2
    assert set(review.candidates) == {1002, 1003}
    for result in review.results.values():
        assert result.checked_count == 2
        assert not numbers(result)


@pytest.mark.parametrize("key", [True, 1.0, "1", None, {}, [], 0, 2147483648])
@pytest.mark.parametrize("source", [ORDERS, ITEMS])
@allure.title("Skip invalid order IDs in {source} without accidental joins")
def test_invalid_key(batch, key, source):
    batch[ORDERS][0].values["order_id"] = 1
    for row in batch[ITEMS][:2]:
        row.values["order_id"] = 1
    batch[source][0].values["order_id"] = key
    review = review_orders(batch)
    assert not numbers(review.results[ITEMS])
    assert not numbers(review.results[ORDERS])
    if source == ORDERS:
        assert review.prior[ITEMS]["DQ-006"].failed_count == 2
        assert 1 not in review.candidates
    else:
        assert review.candidates[1] == (1, (2,))


@allure.title("Unrelated header errors propagate to both good items")
def test_bad_header(batch):
    batch[ORDERS][0].values["customer_id"] = 9999
    review = review_orders(batch)
    assert review.prior[ORDERS]["DQ-006"].failed_count == 1
    assert numbers(review.results[ORDERS]) == []
    assert numbers(review.results[ITEMS]) == [1, 2]


@allure.title("Keep independent header errors without adding redundant item reasons")
def test_multiple_bad_items(batch):
    batch[ORDERS][0].values["status"] = None
    for row in batch[ITEMS][:2]:
        row.values["quantity"] = 0
    review = review_orders(batch)
    assert review.prior[ORDERS]["DQ-002"].failed_count == 1
    assert review.prior[ITEMS]["DQ-004"].failed_count == 2
    assert numbers(review.results[ORDERS]) == [1]
    assert numbers(review.results[ITEMS]) == []


@allure.title("Use original source record numbers after reordering")
def test_nonsequential(batch):
    batch[ITEMS][0] = SourceRecord(ITEMS, 77, batch[ITEMS][0].values)
    batch[ITEMS].reverse()
    batch[ORDERS].reverse()
    assert review_orders(batch).candidates == {1001: (1, (2, 77)), 1002: (2, (3,)), 1003: (3, (4,))}
    batch[ITEMS][-2].values["quantity"] = 0
    assert numbers(review_orders(batch).results[ITEMS]) == [77]


@allure.title("Keep two zero summaries for an empty delivery")
def test_empty(batch):
    review = review_orders({name: [] for name in batch})
    assert not review.candidates
    assert len(review.results) == 2
    assert all(r.checked_count == r.failed_count == 0 for r in review.results.values())
