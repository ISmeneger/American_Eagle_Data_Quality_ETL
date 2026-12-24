"""Integration checks for atomic, repeatable ingestion into PostgreSQL RAW."""

import runpy
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from shutil import copytree
from uuid import UUID, uuid4

import allure
import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from ae_etl.extract import raw
from ae_etl.extract.reader import SourceError

pytestmark = [
    pytest.mark.integration,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("RAW ingestion"),
    allure.severity(allure.severity_level.CRITICAL),
]
SAMPLE = Path(__file__).resolve().parents[2] / "data/samples/valid"
COUNTS = {
    "customers.csv": 3,
    "categories.csv": 3,
    "products.csv": 5,
    "inventory.csv": 6,
    "orders.json": 3,
    "order_items.json": 4,
}
TABLES = [name.split(".")[0] for name in COUNTS]


@pytest.fixture
def batch_id(db_engine: Engine) -> Iterator[UUID]:
    key = uuid4()
    try:
        yield key
    finally:
        with db_engine.begin() as db:
            for table in TABLES:
                db.execute(text(f"DELETE FROM raw.{table} WHERE batch_id=:id"), {"id": key})
            db.execute(text("DELETE FROM audit.etl_runs WHERE batch_id=:id"), {"id": key})


@pytest.fixture
def delivery(tmp_path: Path) -> Path:
    return copytree(SAMPLE, tmp_path / "valid")


def snapshot(engine, key):
    with engine.connect() as db:
        return {
            table: db.execute(
                text(f"""
            SELECT row_to_json(r)::text FROM raw.{table} AS r
            WHERE batch_id=:id ORDER BY record_number
        """),
                {"id": key},
            )
            .scalars()
            .all()
            for table in TABLES
        }


def statuses(engine, key):
    with engine.connect() as db:
        return sorted(
            db.execute(
                text("SELECT status FROM audit.etl_runs WHERE batch_id=:id"), {"id": key}
            ).scalars()
        )


@allure.story("Control delivery")
@allure.title("Commit all 24 records with the expected source values")
def test_control(db_engine, batch_id):
    result = raw.load_raw(db_engine, SAMPLE, batch_id)
    assert result.counts == COUNTS
    assert result.inserted == 24
    assert statuses(db_engine, batch_id) == ["completed"]
    with db_engine.connect() as db:
        assert db.execute(
            text("""
            SELECT price, is_active FROM raw.products WHERE batch_id=:id AND record_number=4
        """),
            {"id": batch_id},
        ).one() == ("59.95", "false")
        assert db.execute(
            text("""
            SELECT payload->>'declared_total',json_typeof(payload->'order_id')
            FROM raw.orders WHERE batch_id=:id AND record_number=1
        """),
            {"id": batch_id},
        ).one() == ("99.85", "number")


@allure.story("Replay")
@allure.title("Preserve values and load timestamps on retry")
def test_retry(db_engine, batch_id):
    first = raw.load_raw(db_engine, SAMPLE, batch_id)
    before = snapshot(db_engine, batch_id)
    assert sum(map(len, before.values())) == 24
    second = raw.load_raw(db_engine, SAMPLE, batch_id)
    assert first.run_id != second.run_id
    assert second.inserted == 0
    assert before == snapshot(db_engine, batch_id)
    assert statuses(db_engine, batch_id) == ["completed"] * 2


@allure.story("Replay")
@allure.title("Serialize concurrent attempts for a single batch")
def test_concurrent(db_engine, batch_id):
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(raw.load_raw, db_engine, SAMPLE, batch_id) for _ in range(2)]
        assert sorted(task.result().inserted for task in attempts) == [0, 24]
    assert sum(map(len, snapshot(db_engine, batch_id).values())) == 24


@allure.story("Replay")
@allure.title("Reject {param_id} under a previously committed batch ID")
@pytest.mark.negative
@pytest.mark.parametrize(
    ("old", "new"),
    [("1,Men", "1,Other"), ("1,Men\n", ""), ("1,Men", "1,Men\n4,Other")],
    ids=["changed-value", "missing-row", "extra-row"],
)
def test_changed_snapshot(db_engine, batch_id, delivery, old, new):
    raw.load_raw(db_engine, delivery, batch_id)
    before = snapshot(db_engine, batch_id)
    path = delivery / "categories.csv"
    path.write_bytes(path.read_bytes().replace(old.encode(), new.encode()))
    with pytest.raises(raw.BatchConflict, match="categories.csv"):
        raw.load_raw(db_engine, delivery, batch_id)
    assert before == snapshot(db_engine, batch_id)
    assert statuses(db_engine, batch_id) == ["completed", "failed"]


@allure.story("Source fidelity")
@allure.title("Keep duplicate rows, blanks, nulls and decimal precision")
def test_values(db_engine, batch_id, delivery):
    (delivery / "categories.csv").write_bytes(b"category_id,name\n001,  \n001,  \n")
    (delivery / "order_items.json").write_bytes(
        b'[{"order_id":1,"sku":"A","unit_price":0.1234567890123456789,"quantity":null}]'
    )
    raw.load_raw(db_engine, delivery, batch_id)
    with db_engine.connect() as db:
        assert (
            db.execute(
                text("SELECT category_id,name FROM raw.categories WHERE batch_id=:id"),
                {"id": batch_id},
            ).all()
            == [("001", "  ")] * 2
        )
        assert db.execute(
            text("""
            SELECT payload->>'unit_price',json_typeof(payload->'quantity')
            FROM raw.order_items WHERE batch_id=:id
        """),
            {"id": batch_id},
        ).one() == ("0.1234567890123456789", "null")


@allure.story("Rollback")
@allure.title("Roll back previous files on a late PostgreSQL error")
@pytest.mark.negative
def test_rollback(db_engine, batch_id, delivery):
    # PostgreSQL TEXT cannot store a zero byte. Customers precede inventory.
    (delivery / "inventory.csv").write_bytes(
        b"sku,product_id,size,stock_quantity\nx,model,\x00,2\n"
    )
    with pytest.raises(SQLAlchemyError):
        raw.load_raw(db_engine, delivery, batch_id)
    assert not any(snapshot(db_engine, batch_id).values())
    assert statuses(db_engine, batch_id) == ["failed"]
    assert raw.load_raw(db_engine, SAMPLE, batch_id).inserted == 24


@allure.story("Command line")
@allure.title("Run the loader against the default sample")
def test_cli(batch_id, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["raw", "--batch-id", str(batch_id)])
    runpy.run_path(raw.__file__, run_name="__main__")
    assert "verified=24 inserted=24" in capsys.readouterr().out


@allure.story("Command line")
@allure.title("Exit with a safe message on {param_id}")
@pytest.mark.negative
@pytest.mark.parametrize(
    "error",
    [SourceError("orders.json: invalid JSON"), SQLAlchemyError("sensitive SQL")],
    ids=["source-error", "database-error"],
)
def test_cli_error(monkeypatch, capsys, batch_id, error):
    def fail(*args):
        raise error

    monkeypatch.setattr(raw, "load_raw", fail)
    monkeypatch.setattr(sys, "argv", ["raw", "--batch-id", str(batch_id)])
    with pytest.raises(SystemExit) as exc:
        raw.main()
    assert exc.value.code == 1
    assert "sensitive SQL" not in capsys.readouterr().err


@allure.story("Source fidelity")
@allure.title("Leave a wrong JSON field type intact for later business validation")
def test_unexpected_array(db_engine, batch_id, delivery):
    (delivery / "order_items.json").write_bytes(
        b'[{"order_id":1,"sku":["A","B"],"unit_price":"1.00","quantity":1}]'
    )
    raw.load_raw(db_engine, delivery, batch_id)
    with db_engine.connect() as db:
        assert db.execute(
            text("SELECT payload->'sku' FROM raw.order_items WHERE batch_id=:id"), {"id": batch_id}
        ).scalar_one() == ["A", "B"]
