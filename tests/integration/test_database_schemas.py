"""Integration tests for PostgreSQL schemas."""

from textwrap import dedent

import allure
import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection

pytestmark = [
    pytest.mark.integration,
    pytest.mark.schema,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("PostgreSQL schemas"),
]

EXPECTED_SCHEMAS = ("raw", "core", "mart", "audit")
EXPECTED_SCHEMA_OWNER = "ae_etl_user"


def attach_schema_query(query: str, schema_name: str) -> None:
    """Attach a parameterized SQL query and its schema parameter."""

    allure.attach(
        dedent(query).strip(),
        name="SQL query",
        attachment_type=allure.attachment_type.TEXT,
    )

    allure.attach(
        schema_name,
        name="Schema parameter",
        attachment_type=allure.attachment_type.TEXT,
    )


@allure.story("Schema existence")
@allure.title("Verify schema existence: {schema_name}")
@allure.severity(allure.severity_level.CRITICAL)
@pytest.mark.parametrize("schema_name", EXPECTED_SCHEMAS)
def test_schema_exists(
    db_connection: Connection,
    schema_name: str,
) -> None:
    """Verify that the required schema exists."""

    with allure.step(f"Check whether schema '{schema_name}' exists"):
        query = """
            SELECT EXISTS (
                SELECT 1
                FROM information_schema.schemata
                WHERE schema_name = :schema_name
            )
        """

        attach_schema_query(query, schema_name)

        result = db_connection.execute(
            text(query),
            {"schema_name": schema_name},
        ).scalar_one()

        allure.attach(
            str(result),
            name="Schema existence result",
            attachment_type=allure.attachment_type.TEXT,
        )

    with allure.step(f"Verify that schema '{schema_name}' is available"):
        assert result is True, f"Missing schema: {schema_name}"


@allure.story("Schema ownership")
@allure.title("Verify schema owner: {schema_name}")
@allure.severity(allure.severity_level.CRITICAL)
@pytest.mark.parametrize("schema_name", EXPECTED_SCHEMAS)
def test_schema_owner(
    db_connection: Connection,
    schema_name: str,
) -> None:
    """Verify the owner of each required schema."""

    with allure.step(f"Retrieve the owner of schema '{schema_name}'"):
        query = """
            SELECT schema_owner
            FROM information_schema.schemata
            WHERE schema_name = :schema_name
        """

        attach_schema_query(query, schema_name)

        owner = db_connection.execute(
            text(query),
            {"schema_name": schema_name},
        ).scalar_one_or_none()

        allure.attach(
            str(owner),
            name="Actual schema owner",
            attachment_type=allure.attachment_type.TEXT,
        )

    with allure.step(f"Verify that the schema owner is '{EXPECTED_SCHEMA_OWNER}'"):
        assert owner == EXPECTED_SCHEMA_OWNER, (
            f"Unexpected owner for schema {schema_name}: "
            f"expected {EXPECTED_SCHEMA_OWNER}, actual {owner}"
        )


@allure.story("Schema documentation")
@allure.title("Verify schema description: {schema_name}")
@allure.severity(allure.severity_level.NORMAL)
@pytest.mark.parametrize("schema_name", EXPECTED_SCHEMAS)
def test_schema_description(
    db_connection: Connection,
    schema_name: str,
) -> None:
    """Verify that each required schema has a description."""

    with allure.step(f"Retrieve the description of schema '{schema_name}'"):
        query = """
            SELECT obj_description(oid, 'pg_namespace')
            FROM pg_namespace
            WHERE nspname = :schema_name
        """

        attach_schema_query(query, schema_name)

        description = db_connection.execute(
            text(query),
            {"schema_name": schema_name},
        ).scalar_one_or_none()

        allure.attach(
            str(description),
            name="Actual schema description",
            attachment_type=allure.attachment_type.TEXT,
        )

    with allure.step("Verify that the schema description is not empty"):
        assert description and description.strip(), f"Missing description for schema {schema_name}"
