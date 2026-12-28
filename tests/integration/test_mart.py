"""Validate installed MART views and reconcile a fresh TC-01 load with Python."""

import json
from collections import defaultdict
from contextlib import contextmanager
from datetime import UTC, date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from shutil import copyfile, copytree
from uuid import uuid4

import allure
import pytest
from sqlalchemy import create_engine

from ae_etl.database import core
from ae_etl.database.audit import ReconciliationError
from ae_etl.database.core import load_core

pytestmark = [
    pytest.mark.integration,
    pytest.mark.reconciliation,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("MART reconciliation"),
    allure.severity(allure.severity_level.CRITICAL),
]
ROOT = Path(__file__).resolve().parents[2]
SQL = ROOT / "sql"
COLUMNS = {
    "daily_sales": [
        ("sale_date", "date"),
        ("paid_orders", "bigint"),
        ("units_sold", "bigint"),
        ("revenue", "numeric"),
        ("avg_order_value", "numeric"),
    ],
    "product_sales": [
        ("product_id", "character varying"),
        ("category_id", "integer"),
        ("units_sold", "bigint"),
        ("revenue", "numeric"),
        ("category_share_pct", "numeric"),
    ],
    "customer_summary": [
        ("customer_id", "integer"),
        ("paid_orders", "bigint"),
        ("total_spent", "numeric"),
        ("avg_order_value", "numeric"),
        ("last_purchase_date", "date"),
    ],
}
SCRIPTS = (
    "01_create_schemas.sql",
    "02_create_raw_tables.sql",
    "03_create_core_tables.sql",
    "04_create_audit_tables.sql",
    "05_create_daily_sales.sql",
    "06_create_product_sales.sql",
    "07_create_customer_summary.sql",
)


VALID = ROOT / "data/samples/valid"


@contextmanager
def temporary_mart(db_engine):
    """Run the real loader only in a database created by this fixture."""
    name = "ae_mart_" + uuid4().hex
    with db_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
        admin.exec_driver_sql(f'CREATE DATABASE "{name}" TEMPLATE template0')
        try:
            engine = create_engine(db_engine.url.set(database=name))
            try:
                with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as db:
                    assert db.exec_driver_sql("SELECT current_database()").scalar_one() == name
                    for file in SCRIPTS:
                        db.exec_driver_sql(
                            (SQL / file).read_text(encoding="utf-8"),
                            execution_options={"no_parameters": True},
                        )
                yield engine
            finally:
                engine.dispose()
        finally:
            admin.exec_driver_sql(f'DROP DATABASE "{name}"')


@pytest.fixture(scope="module")
def control_engine(db_engine):
    with temporary_mart(db_engine) as engine:
        result = load_core(engine, VALID, uuid4())
        assert result.rejected == 0 and sum(result.inserted_core.values()) == 24
        yield engine


@pytest.fixture
def sandbox(control_engine):
    # Closing this connection rolls back every local DML and DDL change.
    with control_engine.connect() as db:
        yield db


@pytest.fixture
def snapshot(request, db_engine):
    engine = (
        db_engine if request.param == "installed" else request.getfixturevalue("control_engine")
    )
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as db:
        db.exec_driver_sql("SET TRANSACTION READ ONLY")
        yield db


def rounded(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def calculate(db):
    """Read individual CORE rows. All filtering, joins and aggregation happen in Python."""

    def rows(table, fields):
        return db.exec_driver_sql(f"SELECT {fields} FROM core.{table}").all()

    buyers = {key: [] for (key,) in rows("customers", "customer_id")}
    categories = dict(rows("products", "product_id, category_id"))
    products = dict(rows("inventory", "sku, product_id"))
    lines = defaultdict(list)
    for order, sku, qty, price in rows("order_items", "order_id, sku, quantity, unit_price"):
        lines[order].append((products[sku], qty, qty * price))

    days = defaultdict(list)
    sold = defaultdict(int)
    revenue = defaultdict(Decimal)
    by_category = defaultdict(Decimal)
    for order, buyer, status, created in rows(
        "orders", "order_id, customer_id, status, created_at"
    ):
        if status != "paid":
            continue
        assert lines[order], f"Paid order {order} has no items"
        day = created.astimezone(UTC).date()
        units, amount = 0, Decimal(0)
        for product, qty, value in lines[order]:
            units += qty
            amount += value
            sold[product] += qty
            revenue[product] += value
            by_category[categories[product]] += value
        days[day].append((units, amount))
        buyers[buyer].append((day, amount))

    daily, product_sales, customers = {}, {}, {}
    for day, orders in days.items():
        amount = sum(v for _, v in orders)
        daily[day] = (len(orders), sum(q for q, _ in orders), amount, rounded(amount / len(orders)))
    for product, value in revenue.items():
        category = categories[product]
        total = by_category[category]
        share = rounded(value * 100 / total) if total else None
        product_sales[product] = (category, sold[product], value, share)
    for buyer, orders in buyers.items():
        spent = sum((v for _, v in orders), Decimal(0))
        avg = rounded(spent / len(orders)) if orders else None
        customers[buyer] = (len(orders), spent, avg, max((d for d, _ in orders), default=None))
    return {"daily_sales": daily, "product_sales": product_sales, "customer_summary": customers}


@pytest.mark.schema
@pytest.mark.parametrize("view", COLUMNS)
@allure.title("MART | Check installed view and column types · {view}")
def test_mart_schema(db_connection, view):
    query = """SELECT c.column_name, c.data_type FROM information_schema.columns c
        JOIN information_schema.views v USING (table_catalog, table_schema, table_name)
        WHERE c.table_schema='mart' AND c.table_name=%s ORDER BY c.ordinal_position"""
    assert db_connection.exec_driver_sql(query, (view,)).all() == COLUMNS[view]


@pytest.mark.parametrize("snapshot", ["installed", "TC-01"], indirect=True)
@pytest.mark.parametrize("view", COLUMNS)
@allure.title("MART | Compare Python and SQL by key · {param_id}")
def test_mart_values(snapshot, view):
    with allure.step("Compute expected values from CORE in one consistent snapshot"):
        expected = calculate(snapshot)[view]
    with allure.step("Check unique keys and compare every value including NULL"):
        records = snapshot.exec_driver_sql(f"SELECT * FROM mart.{view}").all()
        actual = {r[0]: tuple(r[1:]) for r in records}
        allure.attach(
            json.dumps(
                {
                    "expected_rows": len(expected),
                    "actual_rows": len(records),
                    "unique_keys": len(actual),
                }
            ),
            "Row counts",
            allure.attachment_type.JSON,
        )
        assert len(records) == len(actual), f"Duplicate key in {view}"
        assert actual == expected


@pytest.mark.parametrize("snapshot", ["installed", "TC-01"], indirect=True)
@allure.title("MART | Verify all three SQL diagnostics · {param_id}")
def test_mart_sql_check(snapshot):
    assert_clean(diagnostics(snapshot))


def diagnostics(snapshot):
    query = (SQL / "checks/04_verify_mart.sql").read_text(encoding="utf-8")
    report = [dict(row) for row in snapshot.exec_driver_sql(query).mappings()]
    allure.attach(
        json.dumps(report, default=str, indent=2), "CORE to MART", allure.attachment_type.JSON
    )
    return report


def assert_clean(report):
    assert sorted(r["view_name"] for r in report) == sorted(COLUMNS)
    for r in report:
        assert r["result"] == "PASSED", r
        assert r["expected_rows"] == r["actual_rows"]
        assert r["differences"] == r["paid_without_items"] == 0
        assert r["first_incomplete_order"] is None and r["example"] is None


def checked_rows(db):
    expected = calculate(db)
    result = {}
    for name in COLUMNS:
        rows = db.exec_driver_sql(f"SELECT * FROM mart.{name}").all()
        result[name] = {row[0]: tuple(row[1:]) for row in rows}
        assert len(rows) == len(result[name])
        assert result[name] == expected[name]
    assert_clean(diagnostics(db))
    return result


@pytest.fixture
def tc14(tmp_path):
    folder = copytree(VALID, tmp_path / "tc14")
    copyfile(ROOT / "data/samples/invalid/TC-14/order_items.json", folder / "order_items.json")
    return folder


@allure.title("MART-01 | Empty CORE produces three empty views")
def test_mart_empty(db_engine):
    with temporary_mart(db_engine) as engine, engine.connect() as db:
        assert checked_rows(db) == {name: {} for name in COLUMNS}


@allure.title("MART-03 / MART-05 | Replay and a rejected order preserve previous sales")
def test_mart_replay(db_engine, tc14):
    with temporary_mart(db_engine) as engine:
        batch = uuid4()
        first = load_core(engine, VALID, batch)
        with engine.connect() as db:
            before = checked_rows(db)
            assert before["daily_sales"] == {
                date(2026, 10, 1): (1, 3, Decimal("99.85"), Decimal("99.85"))
            }
        with allure.step("Replay TC-01 under its original batch ID"):
            repeat = load_core(engine, VALID, batch)
            assert repeat.run_id != first.run_id
            assert repeat.inserted_raw == sum(repeat.inserted_core.values()) == 0
            assert sum(repeat.reused_core.values()) == 24
            with engine.connect() as db:
                assert checked_rows(db) == before
        with allure.step("TC-14 has zero batch revenue while CORE retains order 1001"):
            negative = load_core(engine, tc14, uuid4())
            assert (negative.rejected, negative.reasons, negative.revenue) == (3, 4, 0)
            with engine.connect() as db:
                assert checked_rows(db) == before


@pytest.mark.negative
@allure.title("MART-04 / MART-12 | Roll back a new paid order after TC-14 and retry")
def test_mart_rollback(db_engine, tc14, monkeypatch):
    with temporary_mart(db_engine) as engine:
        load_core(engine, tc14, uuid4())
        with engine.connect() as db:
            before = checked_rows(db)
            assert not before["daily_sales"] and not before["product_sales"]
            assert before["customer_summary"] == {i: (0, 0, None, None) for i in (1, 2, 3)}
        verify = core.verify_delivery

        def fail_late(run, *args):
            verify(run, *args)
            assert run.connection.exec_driver_sql(
                "SELECT revenue FROM mart.daily_sales"
            ).scalar_one() == Decimal("99.85")
            raise ReconciliationError("MART-12 injected failure")

        batch = uuid4()
        with monkeypatch.context() as patch:
            patch.setattr(core, "verify_delivery", fail_late)
            with pytest.raises(ReconciliationError, match="MART-12"):
                load_core(engine, VALID, batch)
        with engine.connect() as db:
            assert checked_rows(db) == before
        load_core(engine, VALID, batch)
        with engine.connect() as db:
            assert checked_rows(db)["customer_summary"][1][1] == Decimal("99.85")


@pytest.mark.parametrize(
    "amount,spent,average", [("99.85", "199.70", "99.85"), ("10.00", "109.85", "54.93")]
)
@allure.title("MART-06 | Two paid orders on one day · {param_id}")
def test_mart_average(sandbox, amount, spent, average):
    sandbox.exec_driver_sql("INSERT INTO core.orders VALUES (1004,1,'paid','2026-10-01T19:00:00Z')")
    sandbox.exec_driver_sql(
        "INSERT INTO core.order_items VALUES (1004,'DEMO-TEE-S',1,%s)", (Decimal(amount),)
    )
    rows = checked_rows(sandbox)
    assert rows["daily_sales"][date(2026, 10, 1)] == (2, 4, Decimal(spent), Decimal(average))
    assert rows["customer_summary"][1][:3] == (2, Decimal(spent), Decimal(average))


@pytest.mark.parametrize("price,shares", [(70, ("30.00", "70.00")), (60, ("33.33", "66.67"))])
@allure.title("MART-07 | Combine sizes and split category revenue · {price}")
def test_mart_shares(sandbox, price, shares):
    sandbox.exec_driver_sql("UPDATE core.order_items SET unit_price=10 WHERE sku='DEMO-SWEATER-M'")
    sandbox.exec_driver_sql(
        """INSERT INTO core.order_items VALUES
        (1001,'DEMO-SWEATER-L',2,10),(1001,'DEMO-HOODIE-M',1,%s)""",
        (price,),
    )
    rows = checked_rows(sandbox)["product_sales"]
    assert rows["1142_2334_200"] == (1, 3, 30, Decimal(shares[0]))
    assert rows["AE_HOODIE_001"] == (1, 1, price, Decimal(shares[1]))
    assert rows["AE_TEE_001"][-1] == 100


@allure.title("MART-08 | Zero paid amount differs from no purchases")
def test_mart_free(sandbox):
    sandbox.exec_driver_sql("UPDATE core.order_items SET unit_price=0 WHERE order_id=1001")
    rows = checked_rows(sandbox)
    assert rows["customer_summary"][1] == (1, 0, 0, date(2026, 10, 1))
    assert rows["customer_summary"][2] == (0, 0, None, None)
    assert rows["daily_sales"][date(2026, 10, 1)] == (1, 3, 0, 0)
    assert all(row[-1] is None for row in rows["product_sales"].values())


@pytest.mark.parametrize("zone", ["UTC", "Europe/Moscow", "America/New_York"])
@allure.title("MART-09 / MART-11 | UTC date and last paid order · {zone}")
def test_mart_dates(sandbox, zone):
    sandbox.exec_driver_sql(
        "UPDATE core.orders SET created_at='2026-10-02T01:00:00+03:00' WHERE order_id=1001"
    )
    sandbox.exec_driver_sql("SELECT set_config('TimeZone',%s,true)", (zone,))
    sandbox.exec_driver_sql(
        "INSERT INTO core.orders VALUES (1004,1,'paid','2026-10-03T01:00:00+03:00')"
    )
    sandbox.exec_driver_sql("INSERT INTO core.order_items VALUES (1004,'DEMO-TEE-S',1,10)")
    rows = checked_rows(sandbox)
    assert set(rows["daily_sales"]) == {date(2026, 10, 1), date(2026, 10, 2)}
    assert rows["customer_summary"][1] == (
        2,
        Decimal("109.85"),
        Decimal("54.93"),
        date(2026, 10, 2),
    )


@allure.title("MART-10 | Catalog and stock changes preserve historical sales")
def test_mart_catalog(sandbox):
    before = checked_rows(sandbox)
    sandbox.exec_driver_sql("UPDATE core.products SET price=0, is_active=false")
    sandbox.exec_driver_sql("UPDATE core.inventory SET stock_quantity=0")
    assert checked_rows(sandbox) == before


@pytest.mark.negative
@pytest.mark.parametrize(
    "issue,key,mutation",
    [
        ("missing", 2, "WHERE customer_id <> 2"),
        ("duplicate", 3, "UNION ALL SELECT * FROM mart.original WHERE customer_id = 3"),
        ("unexpected", 4, "UNION ALL SELECT 4,0,0,NULL,NULL"),
    ],
    ids=["missing", "duplicate", "unexpected"],
)
@allure.title("SQL diagnostics | {issue} customer {key}")
def test_customer_defect(sandbox, issue, key, mutation):
    sandbox.exec_driver_sql("ALTER VIEW mart.customer_summary RENAME TO original")
    sandbox.exec_driver_sql(
        "CREATE VIEW mart.customer_summary AS SELECT * FROM mart.original " + mutation
    )
    report = diagnostics(sandbox)
    assert len(report) == 3
    (failed,) = [r for r in report if r["result"] != "PASSED"]
    assert failed["result"] == "FAILED" and failed["view_name"] == "customer_summary"
    assert failed["differences"] == 1
    assert failed["example"]["issue"] == issue
    assert failed["example"]["key"] == key


@pytest.mark.negative
@allure.title("SQL diagnostics | Swapped product revenues preserve the grand total")
def test_swapped_revenues(sandbox):
    sandbox.exec_driver_sql("ALTER VIEW mart.product_sales RENAME TO original")
    sandbox.exec_driver_sql("""CREATE VIEW mart.product_sales AS
        SELECT product_id,category_id,units_sold,99.85-revenue AS revenue,category_share_pct
        FROM mart.original""")
    assert sandbox.exec_driver_sql(
        "SELECT sum(revenue) FROM mart.product_sales"
    ).scalar_one() == Decimal("99.85")
    (failed,) = [r for r in diagnostics(sandbox) if r["result"] != "PASSED"]
    assert failed["result"] == "FAILED" and failed["view_name"] == "product_sales"
    assert failed["differences"] == 2
    assert failed["example"]["issue"] == "changed"


@pytest.mark.negative
@allure.title("SQL diagnostics | All three views silently omit a paid order without items")
def test_incomplete_paid_order(sandbox):
    sandbox.exec_driver_sql("INSERT INTO core.orders VALUES (4000,1,'paid',now())")
    report = diagnostics(sandbox)
    assert sorted(r["view_name"] for r in report) == sorted(COLUMNS)
    for row in report:
        assert row["result"] == "FAILED"
        assert row["paid_without_items"] == 1
        assert row["first_incomplete_order"] == 4000
        assert row["differences"] == 0


@allure.title("MART-06 | Equal order totals must both count")
def test_equal_order_totals(sandbox):
    sandbox.exec_driver_sql("UPDATE core.order_items SET unit_price=0 WHERE order_id=1001")
    sandbox.exec_driver_sql("UPDATE core.order_items SET unit_price=5 WHERE sku='DEMO-TEE-S'")
    sandbox.exec_driver_sql("INSERT INTO core.orders VALUES (1004,1,'paid','2026-10-01T19:00:00Z')")
    sandbox.exec_driver_sql("INSERT INTO core.order_items VALUES (1004,'DEMO-TEE-S',1,10)")
    rows = checked_rows(sandbox)
    assert rows["daily_sales"] == {date(2026, 10, 1): (2, 4, 20, 10)}
    assert rows["customer_summary"][1] == (2, 20, 10, date(2026, 10, 1))
