"""Failure paths for the CORE command without PostgreSQL."""

import sys
from unittest.mock import Mock
from uuid import uuid4

import allure
import pytest
from sqlalchemy.exc import SQLAlchemyError

from ae_etl.database import core

pytestmark = [
    pytest.mark.unit,
    pytest.mark.negative,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("CORE loading"),
    allure.story("CORE CLI and SQL reconciliation"),
]


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (ValueError, "Invalid database configuration."),
        (core.SourceError, "Invalid source delivery. Check audit.etl_runs."),
        (core.BatchConflict, "DQ-010: RAW snapshot conflict."),
        (core.CoreConflict, "CORE data conflict. Check audit.etl_runs."),
        (core.ReconciliationError, "DQ-009: source-to-target mismatch."),
        (
            SQLAlchemyError,
            "Database operation failed. Check connection settings and audit.etl_runs.",
        ),
    ],
)
@allure.title("CORE CLI | Safe error for {failure.__name__}")
def test_core_cli_errors(monkeypatch, capsys, failure, message):
    monkeypatch.setattr(sys, "argv", ["core", "--batch-id", str(uuid4())])
    engine = Mock()
    error = failure("private-value")
    factory = Mock(return_value=engine, side_effect=error if failure is ValueError else None)
    monkeypatch.setattr(core, "create_db_engine", factory)
    monkeypatch.setattr(core, "load_core", Mock(side_effect=error))
    with pytest.raises(SystemExit) as exc:
        core.main()
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == message
    assert engine.dispose.call_count == int(failure is not ValueError)
