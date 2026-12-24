"""Verify order reconciliation against independent v1 expectations."""

import json
from copy import deepcopy
from decimal import Decimal, localcontext
from pathlib import Path
from shutil import copyfile, copytree

import allure
import pytest

from ae_etl.extract.reader import SourceRecord, read_batch
from ae_etl.validation.order_totals import reconcile_orders

pytestmark = [
    pytest.mark.unit,
    pytest.mark.dq,
    pytest.mark.reconciliation,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("Order reconciliation"),
    allure.story("DQ-008 | Declared and calculated totals"),
    allure.severity(allure.severity_level.CRITICAL),
]
SAMPLES = Path(__file__).resolve().parents[2] / "data" / "samples"
ORDERS, ITEMS = "orders.json", "order_items.json"


@pytest.fixture
def batch():
    return read_batch(SAMPLES / "valid")


@allure.title("TC-01 | Reconcile all statuses and recognize only paid revenue")
def test_control(batch):
    original = deepcopy(batch)
    result = reconcile_orders(batch)
    assert batch == original
    assert not result.rejected_records
    assert result.total_amount == Decimal("244.75")
    assert result.revenue == Decimal("99.85")
    assert [
        (c.order_id, c.item_numbers, c.status, c.calculated_total) for c in result.comparisons
    ] == [
        (1001, (1, 2), "paid", Decimal("99.85")),
        (1002, (3,), "placed", Decimal("69.95")),
        (1003, (4,), "cancelled", Decimal("74.95")),
    ]
    assert all(
        c.declared_total == c.calculated_total and c.difference == 0 for c in result.comparisons
    )
    rule = result.checks[ORDERS]["DQ-008"]
    assert (rule.source_file, rule.rule_code, rule.checked_count, rule.failed_count) == (
        ORDERS,
        "DQ-008",
        3,
        0,
    )
    assert "DQ-008" not in result.checks[ITEMS]


@pytest.mark.negative
@pytest.mark.parametrize(
    "case,checked,accepted,rejected,revenue",
    [
        ("TC-03", 2, 22, 2, "99.85"),
        ("TC-04", 3, 23, 1, "99.85"),
        ("TC-05", 2, 21, 3, "0.00"),
        ("TC-06", 3, 22, 2, "99.85"),
        ("TC-07", 3, 23, 1, "99.85"),
        ("TC-08", 2, 20, 4, "99.85"),
        ("TC-09", 2, 19, 5, "0.00"),
        ("TC-10", 3, 24, 1, "99.85"),
        ("TC-11", 2, 22, 1, "99.85"),
        ("TC-12", 3, 21, 3, "0.00"),
        ("TC-13", 3, 22, 2, "99.85"),
        ("TC-14", 2, 21, 3, "0.00"),
        ("TC-19", 2, 21, 4, "0.00"),
    ],
)
@allure.title("{case} | Verify eligible orders, rejected rows and revenue")
def test_delivery(case, checked, accepted, rejected, revenue, tmp_path):
    folder = copytree(SAMPLES / "valid", tmp_path / "delivery")
    (source,) = (SAMPLES / "invalid" / case).iterdir()
    copyfile(source, folder / source.name)
    data = read_batch(folder)
    result = reconcile_orders(data)
    rule = result.checks[ORDERS]["DQ-008"]
    allure.attach(
        json.dumps(
            [
                {
                    "record": c.record_number,
                    "declared": str(c.declared_total),
                    "calculated": str(c.calculated_total),
                    "difference": str(c.difference),
                }
                for c in result.comparisons
            ],
            indent=2,
        ),
        name="Order totals (USD)",
        attachment_type=allure.attachment_type.JSON,
    )
    assert rule.checked_count == len(result.comparisons) == checked
    assert rule.failed_count == int(case in ("TC-12", "TC-13"))
    assert len(result.rejected_records) == rejected
    assert sum(map(len, data.values())) - len(result.rejected_records) == accepted
    assert result.revenue == Decimal(revenue)
    if case in ("TC-12", "TC-13"):
        header, lines = (1, [1, 2]) if case == "TC-12" else (3, [4])
        assert result.rejected_records == {(ORDERS, header), *((ITEMS, n) for n in lines)}
        (issue,) = rule.violations
        assert (issue.record_number, issue.field_name) == (header, "declared_total")
        assert [v.record_number for v in result.checks[ITEMS]["DQ-007"].violations] == lines
        assert result.checks[ITEMS]["DQ-007"].checked_count == 4
        assert result.checks[ORDERS]["DQ-007"].failed_count == 0
        assert result.comparisons[header - 1].difference == Decimal("-0.01")


@pytest.mark.negative
@pytest.mark.parametrize("status", ["paid", "placed", "cancelled"])
@pytest.mark.parametrize("amount,delta", [("99.84", "-0.01"), ("99.86", "0.01")])
@allure.title("Detect a signed one-cent mismatch for {status} / {delta}")
def test_cent(batch, status, amount, delta):
    batch[ORDERS][0].values.update(status=status, declared_total=amount)
    result = reconcile_orders(batch)
    assert result.comparisons[0].difference == Decimal(delta)
    assert result.total_amount == Decimal("144.90")
    assert result.revenue == Decimal("0.00")
    assert result.rejected_records == {(ORDERS, 1), (ITEMS, 1), (ITEMS, 2)}


@allure.title("TC-18 | Historical sales ignore catalogue changes")
def test_history(batch):
    batch["products.csv"][0].values["price"] = "79.95"
    assert reconcile_orders(batch).revenue == Decimal("99.85")


@allure.title("Offsetting differences cannot cancel across orders")
def test_offsetting(batch):
    batch[ORDERS][0].values["declared_total"] = "99.86"
    batch[ORDERS][1].values["declared_total"] = "69.94"
    result = reconcile_orders(batch)
    assert sum(c.difference for c in result.comparisons) == 0
    assert result.checks[ORDERS]["DQ-008"].failed_count == 2
    assert result.total_amount == Decimal("74.95")
    assert len(result.rejected_records) == 5


@allure.title("Preserve an earlier item rejection alongside a new amount mismatch")
def test_prior_reasons(batch):
    batch[ITEMS][1].values.update(quantity=0, unit_price="-1.00")
    batch[ORDERS][2].values["declared_total"] = "74.94"
    result = reconcile_orders(batch)
    assert [c.order_id for c in result.comparisons] == [1002, 1003]
    assert len(result.checks[ITEMS]["DQ-004"].violations) == 2
    assert [v.record_number for v in result.checks[ITEMS]["DQ-007"].violations] == [1, 4]
    assert len(result.rejected_records) == 5


@pytest.mark.parametrize("bad", [None, " ", "99.850", 99.85, "-0.01", [], {}])
@allure.title("Skip invalid declared amounts without calculating a false difference")
def test_invalid_amount(batch, bad):
    batch[ORDERS][0].values["declared_total"] = bad
    result = reconcile_orders(batch)
    assert [c.order_id for c in result.comparisons] == [1002, 1003]
    assert not result.checks[ORDERS]["DQ-008"].violations
    assert result.revenue == 0


@allure.title("Reconcile exact cents under a low caller precision")
def test_decimal(batch):
    batch[ORDERS][0].values.update(status=" paid ", declared_total=" 0.30 ")
    batch[ITEMS][0].values["unit_price"] = "0.10"
    batch[ITEMS][1].values["unit_price"] = "0.10"
    with localcontext() as ctx:
        ctx.prec = 2
        result = reconcile_orders(batch)
        assert ctx.prec == 2
    assert result.revenue == Decimal("0.30")
    assert result.total_amount == Decimal("145.20")


@allure.title("Maximum valid quantity and price may exceed the catalogue cap in aggregate")
def test_large(batch):
    batch[ITEMS][0].values.update(quantity=2147483647, unit_price="99999999.99")
    cents = 2147483647 * 9999999999 + 4990
    batch[ORDERS][0].values["declared_total"] = f"{cents // 100}.{cents % 100:02d}"
    result = reconcile_orders(batch)
    assert not result.rejected_records
    assert result.revenue * 100 == cents


@allure.title("Accept a free order with nonempty positions")
def test_free(batch):
    for row in batch[ITEMS][:2]:
        row.values["unit_price"] = "0.00"
    batch[ORDERS][0].values["declared_total"] = "0.00"
    result = reconcile_orders(batch)
    assert not result.rejected_records
    assert str(result.revenue) == "0.00"


@allure.title("Resolve by original record numbers when the lists are reordered")
def test_reorder(batch):
    batch[ORDERS][0] = SourceRecord(
        ORDERS, 75, dict(batch[ORDERS][0].values, declared_total="99.86")
    )
    batch[ITEMS][0] = SourceRecord(ITEMS, 98, batch[ITEMS][0].values)
    batch[ITEMS].reverse()
    batch[ORDERS].reverse()
    result = reconcile_orders(batch)
    assert result.rejected_records == {(ORDERS, 75), (ITEMS, 98), (ITEMS, 2)}
    assert result.comparisons[0].difference == Decimal("0.01")


@allure.title("No eligible orders yields zero totals and zero checked records")
def test_empty(batch):
    result = reconcile_orders({name: [] for name in batch})
    assert not result.comparisons
    assert result.checks[ORDERS]["DQ-008"].checked_count == 0
    assert result.total_amount == result.revenue == Decimal("0.00")
