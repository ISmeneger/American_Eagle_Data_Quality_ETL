"""Opt in with python -m pytest tests/integration/benchmark_etl.py -v -s."""

import json
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from statistics import median
from time import perf_counter
from uuid import uuid4

import allure
import pytest
from sqlalchemy import create_engine

from ae_etl.database.core import load_core
from ae_etl.generate import generate

pytestmark = [pytest.mark.integration, pytest.mark.performance]
SQL = Path(__file__).resolve().parents[2] / "sql"


@contextmanager
def fresh_database(db_engine):
    """Use a new PostgreSQL database for each first load and replay pair."""
    name = "ae_perf_" + uuid4().hex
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


def timed_load(engine, folder, batch):
    start = perf_counter()
    result = load_core(engine, folder, batch)
    return result, perf_counter() - start


def verify_mart(engine, revenue):
    query = (SQL / "checks/04_verify_mart.sql").read_text(encoding="utf-8")
    with engine.connect() as db:
        report = (
            db.exec_driver_sql(query, execution_options={"no_parameters": True}).mappings().all()
        )
        assert sorted(r["view_name"] for r in report) == [
            "customer_summary",
            "daily_sales",
            "product_sales",
        ]
        assert all(r["result"] == "PASSED" for r in report), report
        assert (
            db.exec_driver_sql("SELECT sum(revenue) FROM mart.daily_sales").scalar_one() == revenue
        )


@pytest.mark.parametrize("orders", [30, 300, 1000])
@allure.feature("ETL performance")
@allure.title("Initial load and replay | {orders} orders")
def test_load_and_replay(db_engine, tmp_path, orders):
    folder = tmp_path / "delivery"
    counts = generate(folder, seed=42, customers=100, orders=orders)
    expected = {Path(file).stem: count for file, count in counts.items()}
    assert expected["orders"] == orders
    rows = sum(counts.values())
    source = json.loads((folder / "orders.json").read_text(encoding="utf-8"))
    revenue = sum(Decimal(o["declared_total"]) for o in source if o["status"] == "paid")
    samples = []
    for trial in range(1, 4):
        with fresh_database(db_engine) as engine:
            batch = uuid4()
            first, initial_s = timed_load(engine, folder, batch)
            replay, replay_s = timed_load(engine, folder, batch)
            assert first.run_id != replay.run_id
            assert first.batch_id == replay.batch_id == batch
            assert first.rejected == replay.rejected == 0
            assert first.inserted_raw == rows and replay.inserted_raw == 0
            assert first.inserted_core == replay.reused_core == expected
            assert sum(first.reused_core.values()) == sum(replay.inserted_core.values()) == 0
            assert first.revenue == replay.revenue == revenue
            verify_mart(engine, revenue)
            samples.append({"trial": trial, "initial_s": initial_s, "replay_s": replay_s})
    summary = {
        "seed": 42,
        "orders": orders,
        "source_rows": rows,
        "revenue": str(revenue),
        "samples": samples,
    }
    for phase in ("initial", "replay"):
        seconds = median(s[phase + "_s"] for s in samples)
        summary[phase] = {"median_s": seconds, "source_rows_per_s": rows / seconds}
        print(
            f"\norders={orders} rows={rows} phase={phase} median={seconds:.3f}s rows/s={rows / seconds:.1f}"
        )
    allure.attach(json.dumps(summary, indent=2), "ETL measurements", allure.attachment_type.JSON)
