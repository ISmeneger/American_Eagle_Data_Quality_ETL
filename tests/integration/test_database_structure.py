"""Read-only PostgreSQL 16 contract checks for the ETL storage layers."""

import json

import allure
import pytest
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

pytestmark = [
    pytest.mark.integration,
    pytest.mark.schema,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("PostgreSQL storage structure"),
    allure.severity(allure.severity_level.CRITICAL),
]

# PostgreSQL format_type names, in source order. A trailing ? means nullable.
RAW = (
    "batch_id uuid",
    "source_file text",
    "record_number bigint",
    "loaded_at timestamp with time zone",
)
VIEW = "audit.rejected_records"
COLUMNS = {
    "raw.customers": (*RAW, "customer_id text?", "email text?"),
    "raw.categories": (*RAW, "category_id text?", "name text?"),
    "raw.products": (
        *RAW,
        "product_id text?",
        "category_id text?",
        "name text?",
        "price text?",
        "is_active text?",
    ),
    "raw.inventory": (*RAW, "sku text?", "product_id text?", "size text?", "stock_quantity text?"),
    "raw.orders": (*RAW, "payload json"),
    "raw.order_items": (*RAW, "payload json"),
    "core.customers": ("customer_id integer", "email character varying(120)"),
    "core.categories": ("category_id integer", "name character varying(80)"),
    "core.products": (
        "product_id character varying(40)",
        "category_id integer",
        "name character varying(160)",
        "price numeric(10,2)",
        "is_active boolean",
    ),
    "core.inventory": (
        "sku character varying(32)",
        "product_id character varying(40)",
        "size character varying(12)",
        "stock_quantity integer",
    ),
    "core.orders": (
        "order_id integer",
        "customer_id integer",
        "status character varying(20)",
        "created_at timestamp with time zone",
    ),
    "core.order_items": (
        "order_id integer",
        "sku character varying(32)",
        "quantity integer",
        "unit_price numeric(10,2)",
    ),
    "audit.etl_runs": (
        "run_id uuid",
        "batch_id uuid",
        "started_at timestamp with time zone",
        "finished_at timestamp with time zone?",
        "status text",
        "error_message text?",
    ),
    "audit.file_results": (
        "run_id uuid",
        "source_file text",
        "source_count bigint",
        "accepted_count bigint",
        "rejected_count bigint",
    ),
    "audit.dq_results": (
        "run_id uuid",
        "source_file text",
        "rule_code text",
        "checked_count bigint",
        "failed_count bigint",
    ),
    "audit.rejection_reasons": (
        "reason_id bigint",
        "run_id uuid",
        "source_file text",
        "record_number bigint",
        "rule_code text",
        "field_name text?",
        "reason text",
    ),
    VIEW: (
        "run_id uuid?",
        "batch_id uuid?",
        "source_file text?",
        "record_number bigint?",
        "reason_count bigint?",
    ),
}

# Expected primary key and number of explicit CHECK constraints, excluding NOT NULL.
TABLES = {
    "raw.customers": (("batch_id", "source_file", "record_number"), 2),
    "raw.categories": (("batch_id", "source_file", "record_number"), 2),
    "raw.products": (("batch_id", "source_file", "record_number"), 2),
    "raw.inventory": (("batch_id", "source_file", "record_number"), 2),
    "raw.orders": (("batch_id", "source_file", "record_number"), 3),
    "raw.order_items": (("batch_id", "source_file", "record_number"), 3),
    "core.customers": (("customer_id",), 3),
    "core.categories": (("category_id",), 2),
    "core.products": (("product_id",), 3),
    "core.inventory": (("sku",), 3),
    "core.orders": (("order_id",), 3),
    "core.order_items": (("order_id", "sku"), 2),
    "audit.etl_runs": (("run_id",), 3),
    "audit.file_results": (("run_id", "source_file"), 5),
    "audit.dq_results": (("run_id", "source_file", "rule_code"), 3),
    "audit.rejection_reasons": (("reason_id",), 3),
}

UNIQUE = {
    "core.customers": {("email",)},
    "core.categories": {("name",)},
    "core.inventory": {("product_id", "size")},
    "audit.rejection_reasons": {
        ("run_id", "source_file", "record_number", "rule_code", "field_name", "reason")
    },
}

# All referenced keys in v1 use matching column names on both sides.
REFERENCES = {
    "core.products": {"core.categories"},
    "core.inventory": {"core.products"},
    "core.orders": {"core.customers"},
    "core.order_items": {"core.orders", "core.inventory"},
    "audit.file_results": {"audit.etl_runs"},
    "audit.dq_results": {"audit.file_results"},
    "audit.rejection_reasons": {"audit.dq_results"},
}


def attach(name: str, value: object) -> None:
    """Attach catalog metadata only."""
    allure.attach(
        json.dumps(value, indent=2, default=str),
        name=name,
        attachment_type=allure.attachment_type.JSON,
    )


@allure.story("Relations")
@allure.title("Verify object type and owner of {relation}")
@pytest.mark.parametrize("relation", COLUMNS)
def test_relation(db_connection: Connection, relation: str) -> None:
    """Require an ordinary table or view owned by the ETL role."""
    query = text("""
        SELECT relkind::text, pg_get_userbyid(relowner)
        FROM pg_class WHERE oid = to_regclass(:relation)
    """)
    with allure.step("Read object type and owner"):
        row = db_connection.execute(query, {"relation": relation}).one_or_none()
        assert row is not None, f"Missing object {relation}"
        attach("Type and owner", list(row))
    assert tuple(row) == ("v" if relation == VIEW else "r", "ae_etl_user")


@allure.story("Columns")
@allure.title("Verify ordered columns, types and nullability of {relation}")
@pytest.mark.parametrize("relation", COLUMNS)
def test_columns(db_connection: Connection, relation: str) -> None:
    """Compare ordered signatures including VARCHAR lengths and NUMERIC precision."""
    query = text("""
        SELECT attname, format_type(atttypid, atttypmod), attnotnull
        FROM pg_attribute
        WHERE attrelid = to_regclass(:relation) AND attnum > 0 AND NOT attisdropped
        ORDER BY attnum
    """)
    with allure.step("Read column definitions"):
        rows = db_connection.execute(query, {"relation": relation})
        actual = tuple(
            f"{name} {kind}" + ("" if required else "?") for name, kind, required in rows
        )
        attach("Column comparison", {"expected": COLUMNS[relation], "actual": actual})
    assert actual == COLUMNS[relation]


@allure.story("Keys")
@allure.title("Verify primary, unique and foreign keys of {relation}")
@pytest.mark.parametrize("relation", TABLES)
def test_keys(db_connection: Connection, relation: str) -> None:
    """Compare key columns and fully qualified foreign key targets."""
    schema, table = relation.split(".")
    inspector = inspect(db_connection)
    with allure.step("Inspect keys via SQLAlchemy"):
        pk = inspector.get_pk_constraint(table, schema=schema)
        uq = inspector.get_unique_constraints(table, schema=schema)
        fk = inspector.get_foreign_keys(table, schema=schema, postgresql_ignore_search_path=True)
        attach("Keys", {"primary": pk, "unique": uq, "foreign": fk})
    assert tuple(pk["constrained_columns"]) == TABLES[relation][0]
    assert {tuple(k["column_names"]) for k in uq} == UNIQUE.get(relation, set())
    if relation == "audit.rejection_reasons":
        assert uq[0]["dialect_options"]["postgresql_nulls_not_distinct"]
    expected = {
        (TABLES[target][0], target, TABLES[target][0]) for target in REFERENCES.get(relation, set())
    }
    actual = {
        (
            tuple(k["constrained_columns"]),
            f"{k['referred_schema']}.{k['referred_table']}",
            tuple(k["referred_columns"]),
        )
        for k in fk
    }
    assert actual == expected


@allure.story("Constraints")
@allure.title("Verify CHECK count and constraint validation for {relation}")
@pytest.mark.parametrize("relation", TABLES)
def test_constraints(db_connection: Connection, relation: str) -> None:
    """Check validation flags and explicit CHECK counts. Rule behavior needs data tests."""
    query = text("""
        SELECT conname, contype::text AS kind, convalidated, pg_get_constraintdef(oid) AS definition
        FROM pg_constraint WHERE conrelid = to_regclass(:relation) ORDER BY conname
    """)
    with allure.step("Read constraints and validation flags"):
        rows = [dict(r) for r in db_connection.execute(query, {"relation": relation}).mappings()]
        attach("Constraint definitions", rows)
    assert [r["conname"] for r in rows if not r["convalidated"]] == []
    assert sum(r["kind"] == "c" for r in rows) == TABLES[relation][1]
