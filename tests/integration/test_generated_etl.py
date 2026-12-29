"""End-to-end seed 42 deliveries. Only the dedicated UUID databases receive writes."""

import csv
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import allure
import pytest
from sqlalchemy import create_engine

from ae_etl.database.core import load_core
from ae_etl.generate import generate
from ae_etl.generate_invalid import generate_invalid

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.reconciliation,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("Generated ETL"),
]
SQL = Path(__file__).resolve().parents[2] / "sql"
FILES = (
    "customers.csv",
    "categories.csv",
    "products.csv",
    "inventory.csv",
    "orders.json",
    "order_items.json",
)
VIEWS = ("daily_sales", "product_sales", "customer_summary")
VALID = Decimal("50187.10")
REDUCED = Decimal("50021.59")


@pytest.fixture
def isolated_engine(db_engine):
    name = "ae_generated_" + uuid4().hex
    with db_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
        admin.exec_driver_sql(f'CREATE DATABASE "{name}" TEMPLATE template0')
        try:
            engine = create_engine(db_engine.url.set(database=name))
            try:
                with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as db:
                    assert db.exec_driver_sql("SELECT current_database()").scalar_one() == name
                    for number in range(1, 8):
                        (script,) = SQL.glob(f"{number:02d}_*.sql")
                        db.exec_driver_sql(
                            script.read_text(encoding="utf-8"),
                            execution_options={"no_parameters": True},
                        )
                yield engine
            finally:
                engine.dispose()
        finally:
            admin.exec_driver_sql(f'DROP DATABASE "{name}"')


def check_raw(db, folder, batch_id):
    for filename in FILES:
        table = filename.split(".")[0]
        with (folder / filename).open(encoding="utf-8", newline="") as stream:
            if filename.endswith(".json"):
                expected = json.load(stream)
                projection = "payload::jsonb"
            else:
                expected = list(csv.DictReader(stream))
                projection = (
                    "to_jsonb(r) - ARRAY['batch_id','record_number','source_file','loaded_at']"
                )
        rows = db.exec_driver_sql(
            f"SELECT record_number,{projection} FROM raw.{table} r WHERE batch_id=%s ORDER BY record_number",
            (batch_id,),
        ).all()
        assert [tuple(row) for row in rows] == list(enumerate(expected, 1)), filename


def check_run(db, run, expected_reasons):
    query = (SQL / "checks/03_verify_core_load.sql").read_text(encoding="utf-8")
    query = query.replace("00000000-0000-0000-0000-000000000000", str(run.run_id))
    report = [dict(r) for r in db.exec_driver_sql(query).mappings()]
    allure.attach(
        json.dumps(report, default=str, indent=2), "RAW to CORE", allure.attachment_type.JSON
    )
    assert sorted(r["source_file"] for r in report) == sorted(FILES)
    for row in report:
        assert row["result"] == "PASSED" and row["differences"] == row["bad_totals"] == 0
        assert (row["total_amount"], row["revenue"]) == (run.total_amount, run.revenue)
    reasons = db.exec_driver_sql(
        """SELECT source_file,record_number,rule_code,field_name
    FROM audit.rejection_reasons WHERE run_id=%s""",
        (run.run_id,),
    ).all()
    assert Counter(map(tuple, reasons)) == Counter(expected_reasons)
    assert run.reasons == len(expected_reasons)
    assert run.rejected == len({r[:2] for r in expected_reasons})


def check_mart(db, revenue, paid):
    query = (SQL / "checks/04_verify_mart.sql").read_text(encoding="utf-8")
    report = [dict(r) for r in db.exec_driver_sql(query).mappings()]
    allure.attach(
        json.dumps(report, default=str, indent=2), "CORE to MART", allure.attachment_type.JSON
    )
    assert sorted(r["view_name"] for r in report) == sorted(VIEWS)
    for row in report:
        assert row["result"] == "PASSED" and row["differences"] == row["paid_without_items"] == 0
    daily = db.exec_driver_sql(
        "SELECT sum(revenue),sum(paid_orders),sum(units_sold) FROM mart.daily_sales"
    ).one()
    assert daily[:2] == (revenue, paid)
    assert db.exec_driver_sql(
        "SELECT sum(revenue),sum(units_sold) FROM mart.product_sales"
    ).one() == (revenue, daily[2])
    assert db.exec_driver_sql(
        "SELECT sum(total_spent),sum(paid_orders),count(*) FROM mart.customer_summary"
    ).one() == (revenue, paid, 100)
    return {
        view: db.exec_driver_sql(f"SELECT * FROM mart.{view} ORDER BY 1").all() for view in VIEWS
    }


HEADER = ("orders.json", 1, "DQ-007", None)
SIBLINGS = [("order_items.json", i, "DQ-007", None) for i in (2, 3)]
ALL_ITEMS = [("order_items.json", 1, "DQ-007", None), *SIBLINGS]
BAD_ITEM = [
    HEADER,
    *SIBLINGS,
    ("order_items.json", 1, "DQ-004", "quantity"),
    ("order_items.json", 1, "DQ-004", "unit_price"),
]


@pytest.mark.parametrize(
    "scenario,source,reasons",
    [
        ("valid", 1200, []),
        ("missing-status", 1200, [("orders.json", 1, "DQ-002", "status"), *ALL_ITEMS]),
        ("bad-date", 1200, [("orders.json", 1, "DQ-003", "created_at"), *ALL_ITEMS]),
        ("invalid-item", 1200, BAD_ITEM),
        (
            "duplicate-item",
            1201,
            [
                HEADER,
                *SIBLINGS,
                ("order_items.json", 1, "DQ-005", "order_id, sku"),
                ("order_items.json", 750, "DQ-005", "order_id, sku"),
            ],
        ),
        ("unknown-sku", 1200, [HEADER, *SIBLINGS, ("order_items.json", 1, "DQ-006", "sku")]),
        ("empty-order", 1197, [HEADER]),
        ("wrong-total", 1200, [("orders.json", 1, "DQ-008", "declared_total"), *ALL_ITEMS]),
    ],
)
@allure.title("Seed 42 | Source, RAW, audit, CORE and MART · {scenario}")
def test_generated_delivery(isolated_engine, tmp_path, scenario, source, reasons):
    folder = tmp_path / "batch"
    valid = scenario == "valid"
    if valid:
        generate(folder)
    else:
        generate_invalid(folder, scenario)
    run = load_core(isolated_engine, folder, uuid4())
    assert run.inserted_raw == source
    assert sum(run.reused_core.values()) == 0
    counts = (100, 3, 12, 36, 300, 749) if valid else (100, 3, 12, 36, 299, 746)
    assert run.total_amount == Decimal("148733.12" if valid else "148567.61")
    assert run.revenue == (VALID if valid else REDUCED)
    with isolated_engine.connect() as db:
        check_raw(db, folder, run.batch_id)
        check_run(db, run, reasons)
        for filename, count in zip(FILES, counts, strict=True):
            table = filename.split(".")[0]
            assert (
                db.exec_driver_sql(f"SELECT count(*) FROM core.{table}").scalar_one()
                == count
                == run.inserted_core[table]
            )
        for table, expected in (("orders", 1), ("order_items", 3)):
            assert db.exec_driver_sql(
                f"SELECT count(*) FROM core.{table} WHERE order_id=1000000"
            ).scalar_one() == (expected if valid else 0)
        check_mart(db, run.revenue, 100 if valid else 99)


@allure.title("Seed 42 | Replay and a later rejection retain committed sales")
def test_generated_replay(isolated_engine, tmp_path):
    folder = tmp_path / "valid"
    generate(folder)
    batch = uuid4()
    first = load_core(isolated_engine, folder, batch)
    with isolated_engine.connect() as db:
        snapshot = check_mart(db, VALID, 100)
    replay = load_core(isolated_engine, folder, batch)
    assert replay.run_id != first.run_id
    assert replay.inserted_raw == sum(replay.inserted_core.values()) == 0
    assert sum(replay.reused_core.values()) == 1200
    with isolated_engine.connect() as db:
        check_run(db, replay, [])
        assert check_mart(db, VALID, 100) == snapshot
    invalid = tmp_path / "invalid"
    generate_invalid(invalid, "invalid-item")
    later = load_core(isolated_engine, invalid, uuid4())
    assert later.revenue == REDUCED
    assert later.inserted_raw == 1200 and sum(later.inserted_core.values()) == 0
    assert sum(later.reused_core.values()) == 1196
    with isolated_engine.connect() as db:
        check_run(db, later, BAD_ITEM)
        assert check_mart(db, VALID, 100) == snapshot
