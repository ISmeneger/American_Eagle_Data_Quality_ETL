"""Exercise replay, concurrency and transaction recovery on disposable PostgreSQL databases."""

import json
import runpy
import sys
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from shutil import copyfile, copytree
from threading import Barrier
from uuid import UUID, uuid4

import allure
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from ae_etl.database import connection, core
from ae_etl.database.audit import BatchConflict, CoreConflict
from ae_etl.database.quality import audit_delivery
from ae_etl.extract.raw import load_raw
from ae_etl.extract.reader import FIELDS

pytestmark = [
    pytest.mark.integration,
    pytest.mark.dq,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("CORE loading"),
    allure.severity(allure.severity_level.CRITICAL),
]
ROOT = Path(__file__).resolve().parents[2]
VALID = ROOT / "data/samples/valid"
TABLES = tuple(name.split(".")[0] for name in FIELDS)
DDL = ("02_create_raw_tables.sql", "03_create_core_tables.sql", "04_create_audit_tables.sql")


@pytest.fixture
def isolated(db_engine):
    """Only drop the UUID database successfully created by this fixture."""
    name = "ae_dq010_" + uuid4().hex
    with db_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
        admin.exec_driver_sql(f'CREATE DATABASE "{name}" TEMPLATE template0')
        try:
            engine = create_engine(
                db_engine.url.set(database=name),
                connect_args={
                    "connect_timeout": 5,
                    "options": "-c lock_timeout=15000 -c statement_timeout=30000",
                },
            )
            try:
                with engine.begin() as db:
                    assert db.scalar(text("SELECT current_database()")) == name
                    for schema in ("raw", "core", "audit"):
                        db.exec_driver_sql(f"CREATE SCHEMA {schema}")
                    for filename in DDL:
                        script = (ROOT / "sql" / filename).read_text(encoding="utf-8")
                        body = script.split("BEGIN;", 1)[1].rsplit("COMMIT;", 1)[0]
                        db.exec_driver_sql(body, execution_options={"no_parameters": True})
                yield engine
            finally:
                engine.dispose()
        finally:
            admin.exec_driver_sql(f'DROP DATABASE "{name}"')


def delivery(tmp_path, kind):
    folder = copytree(VALID, tmp_path / kind)
    if kind == "TC-14":
        copyfile(ROOT / "data/samples/invalid/TC-14/order_items.json", folder / "order_items.json")
    if kind == "changed":
        path = folder / "products.csv"
        path.write_bytes(path.read_bytes().replace(b"49.95", b"79.95", 1))
    return folder


def snapshot(db):
    # Include loaded_at and the original JSON text to detect a rewritten RAW snapshot.
    return {
        (schema, table): db.execute(text(f"SELECT t::text FROM {schema}.{table} AS t ORDER BY 1"))
        .scalars()
        .all()
        for schema in ("raw", "core")
        for table in TABLES
    }


def check_run(db, result, partial=False):
    params = {"id": result.run_id}
    assert db.execute(
        text("SELECT batch_id,status,error_message FROM audit.etl_runs WHERE run_id=:id"), params
    ).one() == (result.batch_id, "completed", None)
    accepted, rejected, reasons = (21, 3, 4) if partial else (24, 0, 0)
    assert db.execute(
        text("""SELECT count(*),sum(source_count),sum(accepted_count),sum(rejected_count)
        FROM audit.file_results WHERE run_id=:id"""),
        params,
    ).one() == (6, 24, accepted, rejected)
    for table, count in (
        ("dq_results", 31),
        ("rejected_records", rejected),
        ("rejection_reasons", reasons),
    ):
        assert (
            db.scalar(text(f"SELECT count(*) FROM audit.{table} WHERE run_id=:id"), params) == count
        )
    assert (result.total_amount, result.revenue) == (
        (Decimal("144.90"), Decimal("0.00")) if partial else (Decimal("244.75"), Decimal("99.85"))
    )


def check_failure(db, message):
    failed = db.execute(
        text("SELECT run_id,error_message FROM audit.etl_runs WHERE status='failed'")
    ).one()
    assert failed.error_message == message
    assert (
        db.scalar(
            text("SELECT count(*) FROM audit.file_results WHERE run_id=:id"), {"id": failed.run_id}
        )
        == 0
    )


@pytest.mark.parametrize("case", ["TC-01", "TC-14"])
@allure.title("TC-16 | Replay {case} with unchanged business data and separate audit histories")
@allure.story("DQ-010 | Replay and concurrency")
def test_replay(isolated, tmp_path, case):
    folder = delivery(tmp_path, case)
    key = uuid4()
    first = core.load_core(isolated, folder, key)
    with isolated.connect() as db:
        before = snapshot(db)
    second = core.load_core(isolated, folder, key)
    assert first.run_id != second.run_id
    assert first.inserted_raw == 24
    assert second.inserted_raw == sum(second.inserted_core.values()) == 0
    assert second.reused_core == first.inserted_core
    with isolated.connect() as db:
        assert snapshot(db) == before
        for result in (first, second):
            check_run(db, result, case == "TC-14")


@pytest.mark.parametrize("stage", ["raw", "quality"])
@allure.title("Reuse a committed {stage} snapshot on the first CORE load")
@allure.story("DQ-010 | Replay and concurrency")
def test_promotion(isolated, stage):
    key = uuid4()
    previous = (load_raw if stage == "raw" else audit_delivery)(isolated, VALID, key)
    result = core.load_core(isolated, VALID, key)
    assert previous.run_id != result.run_id
    assert result.inserted_raw == 0
    assert sum(result.inserted_core.values()) == 24
    with isolated.connect() as db:
        check_run(db, result)
        assert db.scalar(
            text("SELECT count(*) FROM audit.file_results WHERE run_id=:id"),
            {"id": previous.run_id},
        ) == (0 if stage == "raw" else 6)


@pytest.mark.negative
@pytest.mark.parametrize("same_id", [True, False])
@allure.title("Reject a changed catalog and preserve committed data | same batch={same_id}")
@allure.story("DQ-010 | Replay and concurrency")
def test_conflicting_price(isolated, tmp_path, same_id):
    first = core.load_core(isolated, VALID, uuid4())
    with isolated.connect() as db:
        before = snapshot(db)
    with pytest.raises(BatchConflict if same_id else CoreConflict):
        core.load_core(
            isolated, delivery(tmp_path, "changed"), first.batch_id if same_id else uuid4()
        )
    with isolated.connect() as db:
        assert snapshot(db) == before
        check_run(db, first)
        check_failure(db, "DQ-010: RAW snapshot conflict" if same_id else "CORE data conflict")


@pytest.mark.parametrize(
    ("case", "same_id"),
    [("TC-01", True), ("TC-14", True), ("TC-01", False), ("changed", True), ("changed", False)],
)
@allure.title("Two concurrent CORE loads | {case} | same batch={same_id}")
@allure.story("DQ-010 | Replay and concurrency")
def test_concurrent(isolated, tmp_path, monkeypatch, case, same_id):
    folder = delivery(tmp_path, case)
    keys = [uuid4(), uuid4()]
    if same_id:
        keys[1] = keys[0]
    folders = [VALID if case == "changed" else folder, folder]
    barrier = Barrier(2, timeout=15)
    store = core.store_batch
    sessions = {}

    def synchronized(run, batch):
        sessions[run.run_id] = run.connection.scalar(text("SELECT pg_backend_pid()"))
        barrier.wait()
        return store(run, batch)

    def worker(index):
        try:
            return core.load_core(isolated, folders[index], keys[index])
        except (BatchConflict, CoreConflict) as exc:
            return exc

    monkeypatch.setattr(core, "store_batch", synchronized)
    with allure.step("Synchronize two live database sessions before RAW locking"):
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(worker, range(2)))
        assert len(set(sessions.values())) == 2
    results = [r for r in outcomes if isinstance(r, core.CoreResult)]
    allure.attach(
        json.dumps(
            [
                {
                    "run": str(r.run_id),
                    "raw": r.inserted_raw,
                    "core": sum(r.inserted_core.values()),
                    "reused": sum(r.reused_core.values()),
                }
                if isinstance(r, core.CoreResult)
                else {"conflict": type(r).__name__}
                for r in outcomes
            ],
            indent=2,
        ),
        name="Concurrent outcomes",
        attachment_type=allure.attachment_type.JSON,
    )
    accepted = 21 if case == "TC-14" else 24
    with allure.step("Read committed data from a separate transaction"), isolated.connect() as db:
        assert set(db.execute(text("SELECT run_id FROM audit.etl_runs")).scalars()) == set(sessions)
        for result in results:
            check_run(db, result, case == "TC-14")
        if case == "changed":
            assert len(results) == 1
            winner = outcomes.index(results[0])
            assert isinstance(outcomes[1 - winner], BatchConflict if same_id else CoreConflict)
            check_failure(db, "DQ-010: RAW snapshot conflict" if same_id else "CORE data conflict")
            price = Decimal("49.95" if winner == 0 else "79.95")
            assert (
                db.scalar(text("SELECT price FROM core.products WHERE product_id='1142_2334_200'"))
                == price
            )
            assert db.scalar(text("SELECT price FROM raw.products WHERE record_number=1")) == str(
                price
            )
        else:
            assert len(results) == 2
            assert sorted(sum(r.inserted_core.values()) for r in results) == [0, accepted]
            assert sorted(sum(r.reused_core.values()) for r in results) == [0, accepted]
        copies = 1 if same_id or case == "changed" else 2
        assert sum(r.inserted_raw for r in results) == 24 * copies
        state = snapshot(db)
        assert sum(len(state["raw", t]) for t in TABLES) == 24 * copies
        assert sum(len(state["core", t]) for t in TABLES) == accepted


# The only targets for fault injection are in the UUID database created by isolated.
INSERT_POINTS = (
    "raw.order_items",
    "audit.file_results",
    "audit.dq_results",
    "audit.rejection_reasons",
    *(f"core.{table}" for table in TABLES),
)


def install_fault(engine, point):
    """A deferred constraint trigger fails during COMMIT, after the completed update."""
    with engine.begin() as db:
        assert db.scalar(text("SELECT current_database()")).startswith("ae_dq010_")
        db.exec_driver_sql("""
            CREATE FUNCTION audit.inject_fault() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'synthetic-private-detail' USING ERRCODE = 'P5960';
            END;
            $$
        """)
        if point in INSERT_POINTS:
            target = point
            clause = f"AFTER INSERT ON {target} FOR EACH ROW"
        else:
            assert point in ("finish", "commit")
            target = "audit.etl_runs"
            timing = "DEFERRED" if point == "commit" else "IMMEDIATE"
            clause = f"""AFTER UPDATE ON audit.etl_runs DEFERRABLE INITIALLY {timing}
                FOR EACH ROW WHEN (NEW.status = 'completed')"""
        db.exec_driver_sql(f"""CREATE CONSTRAINT TRIGGER fail_load {clause}
            EXECUTE FUNCTION audit.inject_fault()""")
    return target


def audit_details(db):
    return {
        name: db.execute(text(f"SELECT t::text FROM audit.{name} t ORDER BY 1")).scalars().all()
        for name in ("file_results", "dq_results", "rejection_reasons")
    }


def histories(db):
    return dict(db.execute(text("SELECT run_id, t::text FROM audit.etl_runs AS t")).all())


@allure.story("Rollback and recovery")
@pytest.mark.negative
@pytest.mark.parametrize(
    ("point", "prior"),
    [
        *((point, "empty") for point in (*INSERT_POINTS, "finish", "commit")),
        ("commit", "raw"),
        ("commit", "quality"),
        ("commit", "core"),
    ],
)
@allure.title("Rollback at {point} with prior state {prior}, then retry TC-14")
def test_transaction_recovery(isolated, tmp_path, point, prior):
    folder = delivery(tmp_path, "TC-14")
    key = uuid4()
    if prior != "empty":
        stage = {"raw": load_raw, "quality": audit_delivery, "core": core.load_core}[prior]
        stage(isolated, folder, key)
    with isolated.connect() as db:
        before = snapshot(db)
        details = audit_details(db)
        previous = histories(db)

    with allure.step("Force a PostgreSQL error at the selected transaction boundary"):
        target = install_fault(isolated, point)
        with pytest.raises(DBAPIError) as error:
            core.load_core(isolated, folder, key)
        assert error.value.orig.sqlstate == "P5960"

    with allure.step("Check all twelve data tables, audit details and prior runs after rollback"):
        with isolated.connect() as db:
            assert snapshot(db) == before
            assert audit_details(db) == details
            check_failure(db, "Database operation failed")
            failed = db.execute(
                text("""
                SELECT run_id,batch_id,finished_at FROM audit.etl_runs WHERE status='failed'
            """)
            ).one()
            assert failed.batch_id == key and failed.finished_at is not None
            after = histories(db)
            assert {k: v for k, v in after.items() if k != failed.run_id} == previous
            assert "synthetic-private-detail" not in after[failed.run_id]

    with allure.step("Remove the test trigger and rerun the same batch"):
        with isolated.begin() as db:
            db.exec_driver_sql(f"DROP TRIGGER fail_load ON {target}")
            db.exec_driver_sql("DROP FUNCTION audit.inject_fault()")
        retry = core.load_core(isolated, folder, key)
        assert retry.run_id not in after
        assert retry.inserted_raw == (24 if prior == "empty" else 0)
        assert sum(retry.inserted_core.values()) == (0 if prior == "core" else 21)
        assert sum(retry.reused_core.values()) == (21 if prior == "core" else 0)
        with isolated.connect() as db:
            check_run(db, retry, partial=True)
            final = histories(db)
            final.pop(retry.run_id)
            assert final == after
            state = snapshot(db)
            assert sum(len(state["raw", t]) for t in TABLES) == 24
            assert sum(len(state["core", t]) for t in TABLES) == 21
        allure.attach(
            json.dumps(
                {
                    "fault": point,
                    "prior": prior,
                    "sqlstate": "P5960",
                    "failed_run": str(failed.run_id),
                    "retry_run": str(retry.run_id),
                    "inserted_raw": retry.inserted_raw,
                    "inserted_core": sum(retry.inserted_core.values()),
                    "reused_core": sum(retry.reused_core.values()),
                },
                indent=2,
            ),
            name="Recovery outcome",
            attachment_type=allure.attachment_type.JSON,
        )


@allure.story("Rollback and recovery")
@allure.title("An independent reader sees only the running attempt until COMMIT")
def test_transaction_visibility(isolated, tmp_path, monkeypatch):
    folder = delivery(tmp_path, "TC-14")
    verify = core.verify_delivery
    observed = []

    def observe(run, *args):
        verify(run, *args)
        with allure.step("Compare writer and reader after DQ-009 and before COMMIT"):
            with isolated.connect() as reader:
                pid = text("SELECT pg_backend_pid()")
                assert reader.scalar(pid) != run.connection.scalar(pid)
                assert reader.execute(text("SELECT run_id,status FROM audit.etl_runs")).one() == (
                    run.run_id,
                    "running",
                )
                assert not any(snapshot(reader).values())
                assert not any(audit_details(reader).values())
                observed.append(run.run_id)

    monkeypatch.setattr(core, "verify_delivery", observe)
    result = core.load_core(isolated, folder, uuid4())
    assert observed == [result.run_id]
    with allure.step("Confirm committed rows and completed status in a fresh transaction"):
        with isolated.connect() as db:
            check_run(db, result, partial=True)
            state = snapshot(db)
            assert sum(len(state["raw", t]) for t in TABLES) == 24
            assert sum(len(state["core", t]) for t in TABLES) == 21


def core_report(engine, run_id):
    sql = (ROOT / "sql/checks/03_verify_core_load.sql").read_text(encoding="utf-8")
    with engine.connect() as db:
        db.exec_driver_sql("SET TRANSACTION READ ONLY")
        rows = db.exec_driver_sql(sql.replace(str(UUID(int=0)), str(run_id))).mappings().all()
    assert len(rows) == 6
    return rows


@allure.story("CORE CLI and SQL reconciliation")
@allure.title("Check TC-01, replay and TC-14 with the read-only DBeaver report")
def test_core_cli_report(isolated, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(connection, "create_db_engine", lambda: isolated)
    key = uuid4()
    tc14 = delivery(tmp_path, "TC-14")
    for case, counts, amount, revenue in [
        ("TC-01", (24, 24, 0), "244.75", "99.85"),
        ("replay", (0, 0, 24), "244.75", "99.85"),
        ("TC-14", (24, 0, 21), "144.90", "0.00"),
    ]:
        with allure.step(case):
            partial = case == "TC-14"
            batch = uuid4() if partial else key
            args = ["core", "--batch-id", str(batch)]
            if partial:
                args.extend(["--source", str(tc14)])
            monkeypatch.setattr(sys, "argv", args)
            with monkeypatch.context() as env:
                env.delitem(sys.modules, "ae_etl.database.core", raising=False)
                runpy.run_module("ae_etl.database.core", run_name="__main__")
            output = capsys.readouterr().out
            run_id = UUID(output.split("run_id=")[1].split()[0])
            assert f"batch_id={batch} run_id={run_id} status=completed" in output
            assert (
                f"inserted_raw={counts[0]} inserted_core={counts[1]} reused_core={counts[2]}"
                in output
            )
            assert f"total_amount={amount} revenue={revenue} USD" in output
            rows = core_report(isolated, run_id)
            assert {r.result for r in rows} == {"PASSED"}
            assert sum(r.raw_rows for r in rows) == 24
            assert sum(r.core_rows for r in rows) == (21 if partial else 24)
            assert sum(r.rejected_rows for r in rows) == (3 if partial else 0)
            assert sum(r.reasons for r in rows) == (4 if partial else 0)
            assert {(r.orders_checked, r.bad_totals, r.total_amount, r.revenue) for r in rows} == {
                (2 if partial else 3, 0, Decimal(amount), Decimal(revenue))
            }
            allure.attach(output, name="CORE command", attachment_type=allure.attachment_type.TEXT)


@allure.story("CORE CLI and SQL reconciliation")
@pytest.mark.negative
@allure.title("CORE report | Detect an unknown run, missing audit, price drift and extra item")
def test_core_cli_sql_drift(isolated):
    key = uuid4()
    assert {r.result for r in core_report(isolated, key)} == {"RUN_NOT_FOUND"}
    raw = load_raw(isolated, VALID, key)
    assert {r.result for r in core_report(isolated, raw.run_id)} == {"NO_FILE_AUDIT"}
    result = core.load_core(isolated, VALID, key)
    with isolated.begin() as db:
        db.exec_driver_sql("UPDATE core.products SET price=0 WHERE product_id='1142_2334_200'")
        db.exec_driver_sql("INSERT INTO core.order_items VALUES(1001,'DEMO-SWEATER-L',1,0.00)")
    rows = core_report(isolated, result.run_id)
    assert {r.source_file: r.differences for r in rows if r.result == "FAILED"} == {
        "products.csv": 2,
        "order_items.json": 1,
    }
