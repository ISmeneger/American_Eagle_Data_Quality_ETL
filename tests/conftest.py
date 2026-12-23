"""Shared pytest configuration and Allure environment reporting."""

import platform
from importlib.metadata import version
from pathlib import Path

import pytest


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Write environment information after a test session with Allure enabled."""

    allure_dir = session.config.getoption("--alluredir", default=None)

    if not allure_dir:
        return

    results_dir = Path(allure_dir)
    results_dir.mkdir(parents=True, exist_ok=True)

    environment = {
        "Project": "American Eagle - Data Quality & ETL Testing",
        "OS": f"{platform.system()} {platform.release()}",
        "Architecture": platform.machine(),
        "Python": platform.python_version(),
        "Pytest": version("pytest"),
        "Pandas": version("pandas"),
        "NumPy": version("numpy"),
        "SQLAlchemy": version("SQLAlchemy"),
        "Psycopg": version("psycopg"),
        "Python-dotenv": version("python-dotenv"),
        "Allure-Pytest": version("allure-pytest"),
        "Pytest-Cov": version("pytest-cov"),
    }

    environment_file = results_dir / "environment.properties"

    environment_file.write_text(
        "".join(f"{key}={value}\n" for key, value in environment.items()),
        encoding="utf-8",
    )
