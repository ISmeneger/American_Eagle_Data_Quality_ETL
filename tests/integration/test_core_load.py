"""Exercise real CORE constraints inside an outer transaction rolled back after each test."""

import csv
import json
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from shutil import copyfile, copytree
from uuid import uuid4

import allure
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ae_etl.database import core
from ae_etl.database.audit import CoreConflict, ReconciliationError
from ae_etl.extract.raw import BatchConflict
from ae_etl.extract.reader import FIELDS, read_batch

pytestmark = [
    pytest.mark.integration,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("CORE loading"),
    allure.severity(allure.severity_level.CRITICAL),
]
SAMPLES = Path(__file__).resolve().parents[2] / "data/samples"
COUNTS = {
    "customers": 3,
    "categories": 3,
    "products": 5,
    "inventory": 6,
    "orders": 3,
    "order_items": 4,
}


class Sandbox:
    """Use PostgreSQL savepoints for the engine.begin calls made by audited_run."""

    def __init__(self, db, folder):
        self.db = db
        self.folder = folder
        self.offset = 10_000 + uuid4().int % 2_000_000_000
        self.prefix = uuid4().hex[:10]

    @contextmanager
    def begin(self):
        with self.db.begin_nested():
            yield self.db

    def load(self, key=None):
        return core.load_core(self, self.folder, key or uuid4())

    def save(self, batch):
        for name, rows in batch.items():
            with (self.folder / name).open("w", encoding="utf-8", newline="") as out:
                if name.endswith(".json"):
                    json.dump([row.values for row in rows], out)
                else:
                    writer = csv.DictWriter(out, FIELDS[name], lineterminator="\n")
                    writer.writeheader()
                    writer.writerows(row.values for row in rows)

    def delivery(self, case=None):
        copytree(SAMPLES / "valid", self.folder, dirs_exist_ok=True)
        if case:
            copyfile(
                SAMPLES / "invalid" / case / "order_items.json", self.folder / "order_items.json"
            )
        batch = read_batch(self.folder)
        for name, rows in batch.items():
            for row in rows:
                v = row.values
                for field in v.keys() & {"customer_id", "category_id", "order_id"}:
                    num = int(v[field]) + self.offset
                    v[field] = num if name.endswith(".json") else str(num)
                for field in v.keys() & {"product_id", "sku", "email", "name"}:
                    v[field] = self.prefix + v[field]
        self.save(batch)


@pytest.fixture
def box(db_connection, tmp_path):
    with db_connection.begin() as txn:
        try:
            sandbox = Sandbox(db_connection, tmp_path)
            sandbox.delivery()
            yield sandbox
        finally:
            txn.rollback()


@allure.title("TC-01 | Insert six tables and report paid revenue")
def test_load(box):
    result = box.load()
    assert result.inserted_core == COUNTS
    assert result.inserted_raw == 24
    assert not any(result.reused_core.values())
    assert result.rejected == result.reasons == 0
    assert (result.total_amount, result.revenue) == (Decimal("244.75"), Decimal("99.85"))
    assert (
        box.db.scalar(
            text("SELECT status FROM audit.etl_runs WHERE run_id=:id"), {"id": result.run_id}
        )
        == "completed"
    )
    assert (
        box.db.scalar(
            text("""SELECT SUM(quantity * unit_price) FROM core.order_items
        WHERE order_id=:id"""),
            {"id": box.offset + 1001},
        )
        == result.revenue
    )


@allure.title("TC-14 | Keep rejected rows in RAW and exclude the entire invalid order from CORE")
def test_partial(box):
    box.delivery("TC-14")
    result = box.load()
    assert result.inserted_core == {**COUNTS, "orders": 2, "order_items": 2}
    assert (result.inserted_raw, result.rejected, result.reasons) == (24, 3, 4)
    assert result.revenue == 0
    assert result.total_amount == Decimal("144.90")
    assert (
        box.db.scalar(
            text("SELECT count(*) FROM core.orders WHERE order_id=:id"), {"id": box.offset + 1001}
        )
        == 0
    )
    assert (
        box.db.scalar(
            text("SELECT count(*) FROM audit.rejection_reasons WHERE run_id=:id"),
            {"id": result.run_id},
        )
        == 4
    )


@pytest.mark.parametrize("same_batch", [True, False])
@allure.title("Reuse matching CORE rows with same_batch={same_batch}")
def test_reuse(box, same_batch):
    first = box.load()
    result = box.load(first.batch_id if same_batch else uuid4())
    assert result.run_id != first.run_id
    assert result.inserted_raw == (0 if same_batch else 24)
    assert result.reused_core == COUNTS
    assert not any(result.inserted_core.values())
    assert result.revenue == first.revenue


@allure.title("Reuse a subset and retain the previously accepted paid order")
def test_subset(box):
    box.load()
    box.delivery("TC-14")
    result = box.load()
    assert sum(result.reused_core.values()) == 21
    assert result.revenue == 0
    assert (
        box.db.scalar(
            text("SELECT status FROM core.orders WHERE order_id=:id"), {"id": box.offset + 1001}
        )
        == "paid"
    )


@pytest.mark.negative
@pytest.mark.parametrize("change", ["price", "email", "items", "missing", "extra"])
@allure.title("Roll back a conflicting delivery | {change}")
def test_conflict(box, change):
    first = box.load()
    batch = read_batch(box.folder)
    if change == "price":
        batch["products.csv"][0].values["price"] = "79.95"
    elif change == "email":
        batch["customers.csv"][2].values["customer_id"] = str(box.offset + 9)
    elif change == "items":
        batch["order_items.json"][0].values["unit_price"] = "49.96"
        batch["orders.json"][0].values["declared_total"] = "99.86"
    elif change == "missing":
        box.db.execute(
            text("DELETE FROM core.order_items WHERE order_id=:id"), {"id": box.offset + 1001}
        )
    else:
        box.db.execute(
            text("INSERT INTO core.order_items VALUES (:id,:sku,1,1.00)"),
            {"id": box.offset + 1001, "sku": box.prefix + "DEMO-SWEATER-L"},
        )
    box.save(batch)
    key = uuid4()
    with pytest.raises(CoreConflict):
        box.load(key)
    assert box.db.execute(
        text("SELECT status,error_message FROM audit.etl_runs WHERE batch_id=:id"), {"id": key}
    ).one() == ("failed", "CORE data conflict")
    assert (
        box.db.scalar(text("SELECT count(*) FROM raw.orders WHERE batch_id=:id"), {"id": key}) == 0
    )
    assert (
        box.db.scalar(
            text(
                "SELECT count(*) FROM audit.file_results JOIN audit.etl_runs USING(run_id) WHERE batch_id=:id"
            ),
            {"id": key},
        )
        == 0
    )
    assert (
        box.db.scalar(
            text("SELECT count(*) FROM audit.file_results WHERE run_id=:id"), {"id": first.run_id}
        )
        == 6
    )


@pytest.mark.negative
@allure.title("TC-17 | Reject a changed RAW snapshot before writing CORE")
def test_raw_conflict(box):
    result = box.load()
    box.delivery("TC-14")
    with pytest.raises(BatchConflict):
        box.load(result.batch_id)


@pytest.mark.negative
@allure.title("Reject a late CHECK violation and retry the full delivery")
def test_rollback(box, monkeypatch):
    original = core.prepare_core

    def broken(batch):
        prepared = original(batch)
        prepared.tables["order_items"][-1].values["quantity"] = 0
        return prepared

    key = uuid4()
    with monkeypatch.context() as patch:
        patch.setattr(core, "prepare_core", broken)
        with pytest.raises(IntegrityError) as error:
            box.load(key)
        assert error.value.orig.sqlstate == "23514"
    result = box.load(key)
    assert result.inserted_raw == 24
    assert result.inserted_core == COUNTS


@pytest.mark.reconciliation
@allure.title("DQ-009 | Six empty inputs reconcile with zero totals")
def test_empty_delivery(box):
    box.save({name: [] for name in FIELDS})
    result = box.load()
    assert result.inserted_raw == sum(result.inserted_core.values()) == result.rejected == 0
    assert result.total_amount == result.revenue == 0


@pytest.mark.reconciliation
@pytest.mark.negative
@pytest.mark.parametrize(
    ("fault", "check"),
    [
        ("TC-15", "source partition"),
        ("swapped", "customers source mapping"),
        ("raw", "customers.csv RAW snapshot"),
        ("balance", "products load counts"),
        ("audit", "audit file counts"),
        ("rejection", "rejected identities"),
        ("value", "products CORE values"),
        ("missing", "inventory CORE values"),
        ("extra", "order_items CORE values"),
        ("revenue", "order totals"),
        ("total", "order totals"),
    ],
)
@allure.title("DQ-009 | Detect {fault}, roll back and retry the same batch")
def test_reconciliation_failure(box, monkeypatch, fault, check):
    if fault == "rejection":
        box.delivery("TC-14")
    key = uuid4()
    verify = core.verify_delivery

    def corrupt(run, batch, prepared, inserted, reused):
        db = run.connection
        rows = prepared.tables["customers"]
        if fault == "TC-15":
            prepared.tables["customers"] = (rows[0], rows[0], rows[2])
        elif fault == "swapped":
            prepared.tables["customers"] = (
                replace(rows[0], values=rows[1].values),
                replace(rows[1], values=rows[0].values),
                rows[2],
            )
        elif fault == "raw":
            db.execute(
                text(
                    "UPDATE raw.customers SET email='changed@example.test' WHERE batch_id=:id AND record_number=1"
                ),
                {"id": key},
            )
        elif fault == "balance":
            inserted["products"] -= 1
        elif fault == "audit":
            db.execute(
                text("""UPDATE audit.file_results SET accepted_count=accepted_count-1,
                rejected_count=rejected_count+1 WHERE run_id=:id AND source_file='products.csv'"""),
                {"id": run.run_id},
            )
        elif fault == "rejection":
            db.execute(
                text("DELETE FROM audit.rejection_reasons WHERE run_id=:id"), {"id": run.run_id}
            )
        elif fault == "value":
            db.execute(
                text("UPDATE core.products SET price=price+0.01 WHERE product_id=:id"),
                {"id": box.prefix + "1142_2334_200"},
            )
        elif fault == "missing":
            db.execute(
                text("DELETE FROM core.inventory WHERE sku=:sku"),
                {"sku": box.prefix + "DEMO-SWEATER-L"},
            )
        elif fault == "extra":
            db.execute(
                text("INSERT INTO core.order_items VALUES (:id,:sku,1,0.00)"),
                {"id": box.offset + 1001, "sku": box.prefix + "DEMO-SWEATER-L"},
            )
        else:
            field = "revenue" if fault == "revenue" else "total_amount"
            prepared = replace(
                prepared, review=replace(prepared.review, **{field: Decimal("0.01")})
            )
        verify(run, batch, prepared, inserted, reused)

    with (
        allure.step("Inject a mismatch just before reconciliation"),
        monkeypatch.context() as patch,
    ):
        patch.setattr(core, "verify_delivery", corrupt)
        with pytest.raises(ReconciliationError) as error:
            box.load(key)
        assert str(error.value) == "DQ-009: " + check
        allure.attach(
            str(error.value), name="Detected mismatch", attachment_type=allure.attachment_type.TEXT
        )
    with allure.step("Check the failed run and rollback of RAW, CORE and audit details"):
        assert box.db.execute(
            text("SELECT status,error_message FROM audit.etl_runs WHERE batch_id=:id"), {"id": key}
        ).one() == ("failed", "DQ-009: source-to-target mismatch")
        assert (
            box.db.scalar(
                text(
                    "SELECT count(*) FROM audit.file_results JOIN audit.etl_runs USING(run_id) WHERE batch_id=:id"
                ),
                {"id": key},
            )
            == 0
        )
        assert (
            box.db.scalar(
                text("SELECT count(*) FROM raw.customers WHERE batch_id=:id"), {"id": key}
            )
            == 0
        )
        assert (
            box.db.scalar(
                text("SELECT count(*) FROM core.customers WHERE customer_id=:id"),
                {"id": box.offset + 1},
            )
            == 0
        )
    with allure.step("Retry without the injected fault"):
        retry = box.load(key)
        assert retry.inserted_raw == 24
        assert sum(retry.inserted_core.values()) == (21 if fault == "rejection" else 24)
