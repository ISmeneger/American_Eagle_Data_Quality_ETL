"""Create a SQLAlchemy engine for PostgreSQL."""

import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import URL, create_engine
from sqlalchemy.engine import Engine

PROJECT_ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = PROJECT_ROOT / ".env"


def get_required_env(name: str) -> str:
    """Return a required environment variable."""
    value = os.getenv(name)

    if value is None or not value.strip():
        raise ValueError(f"Missing required environment variable: {name}")

    return value


def create_db_engine() -> Engine:
    """Create a PostgreSQL engine using environment variables."""
    load_dotenv(ENV_FILE)

    port = int(get_required_env("POSTGRES_PORT"))

    if not 1 <= port <= 65535:
        raise ValueError("POSTGRES_PORT must be between 1 and 65535")

    url = URL.create(
        drivername="postgresql+psycopg",
        username=get_required_env("POSTGRES_USER"),
        password=get_required_env("POSTGRES_PASSWORD"),
        host=get_required_env("POSTGRES_HOST"),
        port=port,
        database=get_required_env("POSTGRES_DB"),
    )

    return create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": 5},
    )
