"""Shared fixtures for PostgreSQL integration tests."""

from collections.abc import Iterator

import pytest
from sqlalchemy.engine import Connection, Engine

from ae_etl.database.connection import create_db_engine


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    """Create one SQLAlchemy engine per test session."""
    engine = create_db_engine()

    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_connection(db_engine: Engine) -> Iterator[Connection]:
    """Provide a database connection for each test."""
    with db_engine.connect() as connection:
        yield connection
