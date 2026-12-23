"""Integration tests for PostgreSQL connectivity."""

import allure
import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection

pytestmark = [
    pytest.mark.integration,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("PostgreSQL connectivity"),
]


@allure.story("Database availability")
@allure.title("Verify PostgreSQL availability")
@allure.severity(allure.severity_level.BLOCKER)
@pytest.mark.smoke
def test_database_is_available(db_connection: Connection) -> None:
    """Verify that PostgreSQL accepts SQL queries."""

    with allure.step("Execute a database availability query"):
        query = "SELECT 1"

        allure.attach(
            query,
            name="SQL query",
            attachment_type=allure.attachment_type.TEXT,
        )

        result = db_connection.execute(text(query)).scalar_one()

        allure.attach(
            str(result),
            name="Database response",
            attachment_type=allure.attachment_type.TEXT,
        )

    with allure.step("Verify that PostgreSQL returns 1"):
        assert result == 1


@allure.story("Database identification")
@allure.title("Verify the target database name")
@allure.severity(allure.severity_level.CRITICAL)
@pytest.mark.smoke
def test_database_name(db_connection: Connection) -> None:
    """Verify connection to the expected database."""

    expected_database = "ae_data_quality"

    with allure.step("Retrieve the current database name"):
        query = "SELECT current_database()"

        allure.attach(
            query,
            name="SQL query",
            attachment_type=allure.attachment_type.TEXT,
        )

        result = db_connection.execute(text(query)).scalar_one()

        allure.attach(
            str(result),
            name="Actual database name",
            attachment_type=allure.attachment_type.TEXT,
        )

    with allure.step(f"Verify that the database is '{expected_database}'"):
        assert result == expected_database


@allure.story("Database identification")
@allure.title("Verify the PostgreSQL user")
@allure.severity(allure.severity_level.CRITICAL)
def test_database_user(db_connection: Connection) -> None:
    """Verify the active database user."""

    expected_user = "ae_etl_user"

    with allure.step("Retrieve the current PostgreSQL user"):
        query = "SELECT current_user"

        allure.attach(
            query,
            name="SQL query",
            attachment_type=allure.attachment_type.TEXT,
        )

        result = db_connection.execute(text(query)).scalar_one()

        allure.attach(
            str(result),
            name="Actual database user",
            attachment_type=allure.attachment_type.TEXT,
        )

    with allure.step(f"Verify that the active user is '{expected_user}'"):
        assert result == expected_user


@allure.story("Database version compatibility")
@allure.title("Verify PostgreSQL major version")
@allure.severity(allure.severity_level.NORMAL)
def test_postgresql_version(db_connection: Connection) -> None:
    """Verify that PostgreSQL 16 is running."""

    expected_major_version = 16

    with allure.step("Retrieve the PostgreSQL server version number"):
        query = "SHOW server_version_num"

        allure.attach(
            query,
            name="SQL query",
            attachment_type=allure.attachment_type.TEXT,
        )

        result = db_connection.execute(text(query)).scalar_one()
        actual_major_version = int(result) // 10000

        allure.attach(
            f"Server version number: {result}\nMajor version: {actual_major_version}",
            name="PostgreSQL version details",
            attachment_type=allure.attachment_type.TEXT,
        )

    with allure.step(f"Verify PostgreSQL major version {expected_major_version}"):
        assert actual_major_version == expected_major_version
