"""Unit tests for PostgreSQL configuration validation."""

from pathlib import Path

import allure
import pytest

from ae_etl.database import connection

pytestmark = [
    pytest.mark.unit,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("Database configuration"),
]

VALID_ENV = {
    "POSTGRES_HOST": "127.0.0.1",
    "POSTGRES_PORT": "5433",
    "POSTGRES_DB": "test_database",
    "POSTGRES_USER": "test_user",
    "POSTGRES_PASSWORD": "dummy_test_password",
}


@pytest.fixture(autouse=True)
def isolated_environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Isolate configuration tests from the real environment file."""

    monkeypatch.setattr(connection, "ENV_FILE", tmp_path / ".env")

    for name, value in VALID_ENV.items():
        monkeypatch.setenv(name, value)


@allure.story("Required environment variables")
@allure.title("Reject missing environment variable: {variable}")
@allure.severity(allure.severity_level.CRITICAL)
@pytest.mark.negative
@pytest.mark.parametrize("variable", list(VALID_ENV))
def test_missing_environment_variable(
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
) -> None:
    """Reject missing required configuration values."""

    with allure.step(f"Remove the required variable '{variable}'"):
        monkeypatch.delenv(variable)

    with allure.step("Verify that a validation error is raised"):
        with pytest.raises(
            ValueError,
            match=f"Missing required environment variable: {variable}",
        ):
            connection.create_db_engine()


@allure.story("Required environment variables")
@allure.title("Reject blank environment variable: {param_id}")
@allure.severity(allure.severity_level.CRITICAL)
@pytest.mark.negative
@pytest.mark.parametrize(
    "value",
    ["", "   "],
    ids=["empty-string", "whitespace"],
)
def test_blank_environment_variable(
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    """Reject empty and whitespace-only values."""

    with allure.step("Set POSTGRES_HOST to a blank value"):
        monkeypatch.setenv("POSTGRES_HOST", value)

    with allure.step("Verify that blank configuration values are rejected"):
        with pytest.raises(
            ValueError,
            match="Missing required environment variable: POSTGRES_HOST",
        ):
            connection.create_db_engine()


@allure.story("Port range validation")
@allure.title("Reject out-of-range PostgreSQL port: {port}")
@allure.severity(allure.severity_level.CRITICAL)
@pytest.mark.negative
@pytest.mark.parametrize(
    "port",
    ["0", "65536"],
    ids=["below-minimum", "above-maximum"],
)
def test_port_out_of_range(
    monkeypatch: pytest.MonkeyPatch,
    port: str,
) -> None:
    """Reject ports outside the allowed range."""

    with allure.step(f"Set POSTGRES_PORT to {port}"):
        monkeypatch.setenv("POSTGRES_PORT", port)

    with allure.step("Verify that ports outside the valid range are rejected"):
        with pytest.raises(
            ValueError,
            match="POSTGRES_PORT must be between 1 and 65535",
        ):
            connection.create_db_engine()


@allure.story("Port format validation")
@allure.title("Reject a non-numeric PostgreSQL port")
@allure.severity(allure.severity_level.NORMAL)
@pytest.mark.negative
def test_non_numeric_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject non-numeric port values."""

    with allure.step("Set POSTGRES_PORT to a non-numeric value"):
        monkeypatch.setenv("POSTGRES_PORT", "abc")

    with allure.step("Verify that a non-numeric port is rejected"):
        with pytest.raises(ValueError, match="invalid literal"):
            connection.create_db_engine()


@allure.story("Port range validation")
@allure.title("Accept valid PostgreSQL boundary port: {port}")
@allure.severity(allure.severity_level.NORMAL)
@pytest.mark.parametrize(
    "port",
    [1, 65535],
    ids=["minimum-port", "maximum-port"],
)
def test_valid_port_boundaries(
    monkeypatch: pytest.MonkeyPatch,
    port: int,
) -> None:
    """Accept both valid port boundaries."""

    with allure.step(f"Set POSTGRES_PORT to the valid boundary value {port}"):
        monkeypatch.setenv("POSTGRES_PORT", str(port))

    with allure.step("Create the SQLAlchemy engine"):
        engine = connection.create_db_engine()

    try:
        with allure.step(f"Verify that the configured port is {port}"):
            assert engine.url.port == port
    finally:
        engine.dispose()
