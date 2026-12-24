"""Verify persisted DQ results in an isolated batch on PostgreSQL 16."""

import json
import runpy
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from shutil import copyfile, copytree
from uuid import uuid4

import allure
import pytest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from ae_etl.database import quality
from ae_etl.extract.raw import BatchConflict, load_raw
from ae_etl.extract.reader import FIELDS, SourceError

pytestmark = [
    pytest.mark.integration,
    pytest.mark.dq,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("Data quality audit"),
    allure.severity(allure.severity_level.CRITICAL),
]
ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "data/samples"
VALID = SAMPLES / "valid"
TABLES = ("rejection_reasons", "dq_results", "file_results")


@pytest.fixture
def key(db_engine):
    value = uuid4()
    try:
        yield value
    finally:
        with db_engine.begin() as db:
            for table in TABLES:
                db.execute(
                    text(f"""DELETE FROM audit.{table} WHERE run_id IN
                    (SELECT run_id FROM audit.etl_runs WHERE batch_id=:id)"""),
                    {"id": value},
                )
            for name in FIELDS:
                table = name.split(".")[0]
                db.execute(text(f"DELETE FROM raw.{table} WHERE batch_id=:id"), {"id": value})
            db.execute(text("DELETE FROM audit.etl_runs WHERE batch_id=:id"), {"id": value})


def delivery(tmp_path, case):
    folder = copytree(VALID, tmp_path / "delivery")
    (source,) = (SAMPLES / "invalid" / case).iterdir()
    copyfile(source, folder / source.name)
    return folder


def stats(db, run):
    return tuple(
        db.scalar(text(f"SELECT count(*) FROM audit.{t} WHERE run_id=:id"), {"id": run})
        for t in TABLES
    )


def raw_count(db, key):
    return sum(
        db.scalar(
            text(f"SELECT count(*) FROM raw.{name.split('.')[0]} WHERE batch_id=:id"), {"id": key}
        )
        for name in FIELDS
    )


def attach_json(name, data):
    allure.attach(
        json.dumps(data, indent=2), name=name, attachment_type=allure.attachment_type.JSON
    )


@allure.title("Verify 6 file summaries, 31 rule summaries and no rejected records")
def test_control(db_engine, key):
    with allure.step("Audit the control batch and verify all 24 records were accepted"):
        result = quality.audit_delivery(db_engine, VALID, key)
        assert (result.source, result.inserted, result.accepted, result.rejected) == (24, 24, 24, 0)
    with allure.step("Check PostgreSQL summaries and DQ-008 for all three orders"):
        with db_engine.connect() as db:
            assert stats(db, result.run_id) == (0, 31, 6)
            assert db.execute(
                text("""SELECT checked_count,failed_count FROM audit.dq_results
            WHERE run_id=:id AND rule_code='DQ-008'"""),
                {"id": result.run_id},
            ).one() == (3, 0)


@pytest.mark.negative
@pytest.mark.parametrize(
    "case,accepted,rejected,reasons",
    [
        ("TC-03", 22, 2, 2),
        ("TC-04", 23, 1, 1),
        ("TC-05", 21, 3, 3),
        ("TC-06", 22, 2, 2),
        ("TC-07", 23, 1, 1),
        ("TC-08", 20, 4, 4),
        ("TC-09", 19, 5, 5),
        ("TC-10", 24, 1, 1),
        ("TC-11", 22, 1, 1),
        ("TC-12", 21, 3, 3),
        ("TC-13", 22, 2, 2),
        ("TC-14", 21, 3, 4),
        ("TC-19", 21, 4, 4),
    ],
)
@allure.title("{case} | Reconcile persisted totals, rule failures and rejection reasons")
def test_rejections(db_engine, key, tmp_path, case, accepted, rejected, reasons):
    with allure.step("Audit the six input files with the selected change"):
        result = quality.audit_delivery(db_engine, delivery(tmp_path, case), key)
        params = {"id": result.run_id}
    with db_engine.connect() as db:
        with allure.step("Check RAW count, run status and audit table counts"):
            assert stats(db, result.run_id) == (reasons, 31, 6)
            assert raw_count(db, key) == accepted + rejected
            assert (
                db.scalar(text("SELECT status FROM audit.etl_runs WHERE run_id=:id"), params)
                == "completed"
            )
        with allure.step("Compare expected counts with the six persisted file summaries"):
            totals = db.execute(
                text("""SELECT sum(source_count),sum(accepted_count),sum(rejected_count)
                FROM audit.file_results WHERE run_id=:id"""),
                params,
            ).one()
            expected = {"source": accepted + rejected, "accepted": accepted, "rejected": rejected}
            actual = dict(zip(expected, map(int, totals), strict=True))
            attach_json("File totals", {"expected": expected, "actual": actual})
            assert totals == (accepted + rejected, accepted, rejected)
        with allure.step("Count rejected records and their individual reasons"):
            records = db.execute(
                text("""SELECT source_file,record_number,reason_count
                FROM audit.rejected_records WHERE run_id=:id ORDER BY source_file,record_number"""),
                params,
            ).all()
            attach_json("Rejected source records", [dict(r._mapping) for r in records])
            assert len(records) == rejected
            assert sum(r.reason_count for r in records) == reasons
        with allure.step("Reconcile failed counts by rule against distinct rejected records"):
            assert not db.execute(
                text("""SELECT 1 FROM audit.dq_results d
                LEFT JOIN audit.rejection_reasons r USING (run_id,source_file,rule_code)
                WHERE d.run_id=:id GROUP BY d.source_file,d.rule_code,d.failed_count
                HAVING count(DISTINCT r.record_number) <> d.failed_count"""),
                params,
            ).all()
        if case == "TC-14":
            with allure.step("Verify both invalid fields and the two cascading rejections"):
                assert ("order_items.json", 2, 2) in records
                details = db.execute(
                    text("""SELECT source_file, record_number, rule_code, field_name
                        FROM audit.rejection_reasons WHERE run_id=:id
                        ORDER BY source_file, record_number, rule_code, field_name"""),
                    params,
                ).all()
                expected_details = [
                    ("order_items.json", 1, "DQ-007", None),
                    ("order_items.json", 2, "DQ-004", "quantity"),
                    ("order_items.json", 2, "DQ-004", "unit_price"),
                    ("orders.json", 1, "DQ-007", None),
                ]
                attach_json(
                    "TC-14 rejection details",
                    {
                        "columns": ["file", "record", "rule", "field"],
                        "expected": expected_details,
                        "actual": [tuple(row) for row in details],
                    },
                )
                assert details == expected_details
        if case == "TC-12":
            with allure.step("Verify DQ-008 and the rejection of both order items"):
                assert db.execute(
                    text("""SELECT rule_code,record_number,field_name FROM audit.rejection_reasons
                    WHERE run_id=:id ORDER BY rule_code,record_number"""),
                    params,
                ).all() == [
                    ("DQ-007", 1, None),
                    ("DQ-007", 2, None),
                    ("DQ-008", 1, "declared_total"),
                ]


@allure.title("Reuse an existing RAW-only delivery without changing its run")
def test_existing_raw(db_engine, key):
    with allure.step("Load RAW and audit the same batch"):
        initial = load_raw(db_engine, VALID, key)
        result = quality.audit_delivery(db_engine, VALID, key)
    with allure.step("Verify that the audit reused RAW and preserved the first run"):
        assert result.inserted == 0 and result.accepted == 24
        with db_engine.connect() as db:
            assert stats(db, initial.run_id) == (0, 0, 0)
            assert stats(db, result.run_id) == (0, 31, 6)
            assert raw_count(db, key) == 24


@allure.title("Concurrent retries keep separate audit histories and a single snapshot")
def test_concurrent(db_engine, key, tmp_path):
    with allure.step("Submit two concurrent audits of the same TC-14 batch"):
        directory = delivery(tmp_path, "TC-14")
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [
                pool.submit(quality.audit_delivery, db_engine, directory, key) for _ in range(2)
            ]
            results = [job.result(timeout=30) for job in jobs]
    with allure.step("Check for two run IDs and only one insertion of 24 rows"):
        attach_json(
            "Concurrent runs",
            [
                {
                    "run_id": str(r.run_id),
                    "inserted": r.inserted,
                    "accepted": r.accepted,
                    "rejected": r.rejected,
                    "reasons": r.reason_count,
                }
                for r in results
            ],
        )
        assert sorted(r.inserted for r in results) == [0, 24]
        assert len({r.run_id for r in results}) == 2
    with allure.step("Verify one RAW snapshot and two independent audit summaries"):
        with db_engine.connect() as db:
            assert raw_count(db, key) == 24
            for r in results:
                assert stats(db, r.run_id) == (4, 31, 6)


@pytest.mark.negative
@allure.title("Roll back RAW and audit summaries after a late PostgreSQL failure")
def test_rollback(db_engine, key, tmp_path, monkeypatch):
    directory = delivery(tmp_path, "TC-14")
    write = quality._write_results

    def fail(run, counts, review):
        write(run, counts, review)
        assert stats(run.connection, run.run_id) == (4, 31, 6)
        run.connection.execute(text("SELECT 1/0"))

    with allure.step("Trigger a database error after writing audit summaries"):
        with monkeypatch.context() as patch:
            patch.setattr(quality, "_write_results", fail)
            with pytest.raises(SQLAlchemyError):
                quality.audit_delivery(db_engine, directory, key)
    with allure.step("Verify rollback and the retained failure status"):
        with db_engine.connect() as db:
            run, status, message = db.execute(
                text("""SELECT run_id,status,error_message
                FROM audit.etl_runs WHERE batch_id=:id"""),
                {"id": key},
            ).one()
            assert (status, message) == ("failed", "Database operation failed")
            assert stats(db, run) == (0, 0, 0)
            assert raw_count(db, key) == 0
    with allure.step("Retry the same batch after rollback"):
        assert quality.audit_delivery(db_engine, directory, key).inserted == 24


@pytest.mark.negative
@allure.title("Reject a changed delivery without altering committed results")
def test_conflict(db_engine, key, tmp_path):
    with allure.step("Resubmit the batch ID with changed order totals and expect a conflict"):
        first = quality.audit_delivery(db_engine, VALID, key)
        with pytest.raises(BatchConflict):
            quality.audit_delivery(db_engine, delivery(tmp_path, "TC-12"), key)
    with allure.step("Check that only the original run has summaries and RAW is intact"):
        with db_engine.connect() as db:
            assert stats(db, first.run_id) == (0, 31, 6)
            failed = db.scalar(
                text("SELECT run_id FROM audit.etl_runs WHERE batch_id=:id AND status='failed'"),
                {"id": key},
            )
            assert failed and stats(db, failed) == (0, 0, 0)
            assert raw_count(db, key) == 24


@pytest.mark.negative
@allure.title("TC-02 | A structural failure leaves only a safe run summary")
def test_source_error(db_engine, key, tmp_path):
    with allure.step("Submit TC-02 and expect a source format error"):
        with pytest.raises(SourceError):
            quality.audit_delivery(db_engine, delivery(tmp_path, "TC-02"), key)
    with allure.step("Check the safe failure message and absence of partial writes"):
        with db_engine.connect() as db:
            run, status, message = db.execute(
                text("""SELECT run_id,status,error_message FROM audit.etl_runs
                WHERE batch_id=:id"""),
                {"id": key},
            ).one()
            assert (status, message) == ("failed", "Invalid source format: orders.json")
            assert stats(db, run) == (0, 0, 0)
            assert raw_count(db, key) == 0


@allure.title("Six empty inputs still produce complete zero summaries")
def test_empty(db_engine, key, tmp_path):
    with allure.step("Audit six files with no input records"):
        for name, fields in FIELDS.items():
            (tmp_path / name).write_text(
                "[]" if name.endswith(".json") else ",".join(fields), encoding="utf-8"
            )
        result = quality.audit_delivery(db_engine, tmp_path, key)
    with allure.step("Verify zero counts and complete file and rule summaries"):
        assert result.source == result.inserted == result.accepted == result.rejected == 0
        with db_engine.connect() as db:
            assert stats(db, result.run_id) == (0, 31, 6)


@allure.title("CLI | Report accepted rows and paid revenue")
def test_cli(key, monkeypatch, capsys):
    with allure.step("Run the quality CLI on the control batch"):
        monkeypatch.setattr(sys, "argv", ["quality", "--batch-id", str(key)])
        runpy.run_path(quality.__file__, run_name="__main__")
        out = capsys.readouterr().out
    with allure.step("Check row counts, total amount and paid revenue"):
        assert "source=24 inserted=24 accepted=24 rejected=0 reasons=0" in out
        assert "total_amount=244.75 revenue=99.85 USD" in out


@pytest.mark.negative
@pytest.mark.parametrize("error", [SourceError, BatchConflict, SQLAlchemyError])
def test_cli_error(error, monkeypatch, capsys):
    allure.dynamic.title(f"CLI | Suppress sensitive details on {error.__name__}")

    def fail(*args):
        raise error("sensitive-input")

    with allure.step("Simulate a CLI failure"):
        monkeypatch.setattr(quality, "audit_delivery", fail)
        monkeypatch.setattr(sys, "argv", ["quality", "--batch-id", str(uuid4())])
        with pytest.raises(SystemExit) as caught:
            quality.main()
    with allure.step("Check exit code and ensure stderr hides sensitive input"):
        assert caught.value.code == 1
        assert "sensitive-input" not in capsys.readouterr().err
