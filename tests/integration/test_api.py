"""Loopback contract tests and isolated PostgreSQL reconciliation."""

import json
import runpy
import shutil
import sys
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from threading import Thread
from uuid import uuid4

import allure
import pytest
import requests
from sqlalchemy import create_engine

from ae_etl import local_api as api
from ae_etl.database.audit import BatchConflict
from ae_etl.database.core import load_core
from ae_etl.extract import api as client
from ae_etl.extract.reader import SourceError, read_batch
from ae_etl.generate_invalid import generate_invalid

pytestmark = [pytest.mark.integration, allure.feature("Local REST API")]
SQL = Path(__file__).resolve().parents[2] / "sql"


@contextmanager
def running(source):
    with api.make_server(source) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture(scope="module")
def port():
    with running(api.SAMPLE) as value:
        yield value


@pytest.fixture(scope="module")
def http():
    with requests.Session() as session:
        session.trust_env = False
        yield session


@pytest.mark.parametrize(
    "query",
    [
        "page=0",
        "page=1000001",
        "limit=101",
        "limit=0",
        "page=-1",
        "page=",
        "page=2&page=3",
        "foo=1",
        "page",
        "limit=2&page=1&extra=0",
    ],
)
def test_bad_query(http, port, query):
    response = http.get(f"http://127.0.0.1:{port}/v1/orders?{query}", timeout=3)
    assert response.status_code == 400
    assert response.json() == {"error": "invalid_pagination"}


@pytest.mark.parametrize(
    "method,path,status",
    [
        ("GET", "missing", 404),
        ("POST", "orders", 405),
        ("DELETE", "orders", 405),
        ("PUT", "orders", 405),
        ("PATCH", "orders", 405),
    ],
)
def test_routes(http, port, method, path, status):
    response = http.request(method, f"http://127.0.0.1:{port}/v1/{path}", timeout=3)
    assert response.status_code == status and "error" in response.json()
    if status == 405:
        assert response.headers["Allow"] == "GET"


def test_health_contract(http, port):
    response = http.get(f"http://127.0.0.1:{port}/health", timeout=3)
    assert response.status_code == 200
    assert response.headers["Content-Type"].split(";")[0] == "application/json"
    body = response.json()
    assert body["status"] == "ok"
    snapshot = body["snapshot"]
    assert isinstance(snapshot, str) and len(snapshot) == 32
    assert all(c in "0123456789abcdef" for c in snapshot)


def test_default_pagination(http, port):
    response = http.get(f"http://127.0.0.1:{port}/v1/orders", timeout=3)
    assert response.status_code == 200
    body = response.json()
    assert (body["page"], body["limit"], body["total"]) == (1, 100, 3)
    assert [item["order_id"] for item in body["items"]] == [1001, 1002, 1003]


def test_last_allowed_page(http, port):
    url = f"http://127.0.0.1:{port}/v1/orders?page=1000000&limit=1"
    response = http.get(url, timeout=3)
    assert response.status_code == 200
    body = response.json()
    assert (body["page"], body["limit"], body["total"]) == (1_000_000, 1, 3)
    assert body["items"] == []


def test_pages(http, port):
    base = f"http://127.0.0.1:{port}"
    health = http.get(base + "/health", timeout=3).json()
    assert health["status"] == "ok"
    for page, ids in enumerate(([1001, 1002], [1003], []), 1):
        response = http.get(base + f"/v1/orders?limit=2&page={page}", timeout=3)
        assert response.status_code == 200
        body = response.json()
        assert body["total"] == 3 and body["snapshot"] == health["snapshot"]
        assert [item["order_id"] for item in body["items"]] == ids


def test_cli(port, monkeypatch, tmp_path, capsys):
    output = tmp_path / "api"
    monkeypatch.setattr(
        sys, "argv", ["client", "--output", str(output), "--port", str(port), "--limit", "2"]
    )
    client.main()
    assert "files=6 source=24" in capsys.readouterr().out
    assert read_batch(output) == read_batch(api.SAMPLE)
    with pytest.raises(SystemExit, match="2"):
        client.main()
    assert read_batch(output) == read_batch(api.SAMPLE)


def test_server_cli(monkeypatch):
    def interrupt(self):
        raise KeyboardInterrupt

    monkeypatch.setattr(api.ThreadingHTTPServer, "serve_forever", interrupt)
    monkeypatch.setattr(sys, "argv", ["api", "--port", "0"])
    api.main()
    monkeypatch.setattr(sys, "argv", ["api", "--port", "65536"])
    with pytest.raises(SystemExit, match="2"):
        api.main()


def test_invalid_limit(tmp_path):
    with pytest.raises(ValueError, match="Invalid"):
        client.download(tmp_path / "bad", limit=0)


@pytest.mark.parametrize(
    "failure",
    [
        "timeout",
        "503",
        "redirect",
        "html",
        "json",
        "duplicate",
        "fields",
        "metadata",
        "snapshot",
        "total",
        "short",
        "record",
        "csv",
    ],
)
def test_failed_page(port, tmp_path, monkeypatch, failure):
    original = requests.Session.get

    def broken(self, url, **kwargs):
        if kwargs["params"]["page"] == 1:
            return original(self, url, **kwargs)
        if failure == "timeout":
            raise requests.Timeout()
        response = original(self, url, **kwargs)
        data = response.json()
        if failure in ("503", "redirect"):
            response.status_code = 503 if failure == "503" else 302
        elif failure == "html":
            response.headers["Content-Type"] = "text/html"
        elif failure in ("json", "duplicate"):
            # Without duplicate-key detection the second page would be valid.
            response._content = b"{" if failure == "json" else b'{"page":2,' + response.content[1:]
            return response
        elif failure == "fields":
            del data["page"]
        elif failure == "metadata":
            data["page"] = float(data["page"])  # Same value, wrong JSON number format.
        elif failure == "snapshot":
            data["snapshot"] = "new"
        elif failure == "total":
            data["total"] += 1
        elif failure == "short":
            data["items"] = []
        elif failure == "record":
            del data["items"][0]["email"]
        else:
            data["items"][0]["customer_id"] = 1
        response._content = json.dumps(data).encode()
        return response

    monkeypatch.setattr(requests.Session, "get", broken)
    with pytest.raises(SourceError):
        client.download(tmp_path / "bad", port=port, limit=2)
    assert not list(tmp_path.iterdir())


def test_write_failure(port, tmp_path, monkeypatch):
    original = Path.replace

    def fail(path, target):
        if path.name == "orders.json":
            raise OSError("disk error")
        return original(path, target)

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError, match="disk error"):
        client.download(tmp_path / "bad", port=port)
    assert not list(tmp_path.iterdir())


@pytest.fixture
def api_db(db_engine):
    name = "ae_api_" + uuid4().hex
    with db_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
        admin.exec_driver_sql(f'CREATE DATABASE "{name}" TEMPLATE template0')
        try:
            engine = create_engine(db_engine.url.set(database=name))
            try:
                with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as db:
                    assert db.exec_driver_sql("SELECT current_database()").scalar_one() == name
                    for number in range(1, 8):
                        (script,) = SQL.glob(f"{number:02d}_*.sql")
                        db.exec_driver_sql(
                            script.read_text(encoding="utf-8"),
                            execution_options={"no_parameters": True},
                        )
                yield engine
            finally:
                engine.dispose()
        finally:
            admin.exec_driver_sql(f'DROP DATABASE "{name}"')


@pytest.mark.e2e
@pytest.mark.parametrize(
    "case,source_rows,rejected,revenue",
    [("valid", 24, 0, "99.85"), ("wrong-total", 1200, 4, "50021.59")],
)
def test_api_to_mart(api_db, tmp_path, case, source_rows, rejected, revenue):
    source = api.SAMPLE
    if case != "valid":
        source = tmp_path / "source"
        generate_invalid(source, case)
    output = tmp_path / "api"
    batch = uuid4()
    with running(source) as local_port:
        counts = client.download(output, port=local_port, limit=17)
        assert sum(counts.values()) == source_rows
        assert read_batch(output) == read_batch(source)
        first = load_core(api_db, output, batch)
        repeat = tmp_path / "repeat"
        client.download(repeat, port=local_port, limit=100)
        second = load_core(api_db, repeat, batch)
    assert first.run_id != second.run_id
    assert first.inserted_raw == source_rows and second.inserted_raw == 0
    assert first.rejected == second.rejected == rejected
    assert (
        sum(first.inserted_core.values())
        == sum(second.reused_core.values())
        == source_rows - rejected
    )
    assert sum(second.inserted_core.values()) == 0
    assert first.revenue == second.revenue == Decimal(revenue)
    with api_db.connect() as db:
        assert db.exec_driver_sql(
            "SELECT SUM(revenue) FROM mart.daily_sales"
        ).scalar_one() == Decimal(revenue)
        for run in (first, second):
            query = (
                (SQL / "checks/03_verify_core_load.sql")
                .read_text(encoding="utf-8")
                .replace("00000000-0000-0000-0000-000000000000", str(run.run_id))
            )
            rows = db.exec_driver_sql(query).mappings().all()
            assert len(rows) == 6 and all(r["result"] == "PASSED" for r in rows)
        report = (
            db.exec_driver_sql(
                (SQL / "checks/04_verify_mart.sql").read_text(encoding="utf-8"),
                execution_options={"no_parameters": True},
            )
            .mappings()
            .all()
        )
        allure.attach(
            json.dumps([dict(r) for r in report], default=str, indent=2),
            "API to MART",
            allure.attachment_type.JSON,
        )
        assert len(report) == 3 and all(r["result"] == "PASSED" for r in report)


@pytest.mark.parametrize("module", ["ae_etl.local_api", "ae_etl.extract.api"])
def test_module_help(module, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [module, "--help"])
    monkeypatch.delitem(sys.modules, module)
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_module(module, run_name="__main__")
    assert exit_info.value.code == 0
    assert "--port" in capsys.readouterr().out


@pytest.mark.e2e
def test_exponent_quantity_preserves_rejection_on_replay(api_db, tmp_path):
    """A decimal token must not become an accepted integer through RAW or HTTP."""
    source = shutil.copytree(api.SAMPLE, tmp_path / "source")
    path = source / "order_items.json"
    original = path.read_text(encoding="utf-8")
    path.write_text(
        original.replace('"quantity": 1', '"quantity": 1e0', 1), encoding="utf-8", newline="\n"
    )
    output = tmp_path / "download"
    batch = uuid4()
    first = load_core(api_db, source, batch)
    with running(source) as port:
        client.download(output, port=port, limit=2)
    repeat = load_core(api_db, output, batch)
    assert first.rejected == repeat.rejected == 3
    assert first.revenue == repeat.revenue == Decimal("0.00")
    assert repeat.inserted_raw == sum(repeat.inserted_core.values()) == 0
    for folder in (source, output):
        quantity = read_batch(folder)["order_items.json"][0].values["quantity"]
        assert isinstance(quantity, Decimal) and quantity == 1
    with api_db.connect() as db:
        raw = db.exec_driver_sql(
            "SELECT payload::text FROM raw.order_items WHERE record_number = 1"
        ).scalar_one()
        assert isinstance(json.loads(raw, parse_float=Decimal)["quantity"], Decimal)
        assert db.exec_driver_sql("SELECT count(*) FROM mart.daily_sales").scalar_one() == 0
    with pytest.raises(BatchConflict):
        load_core(api_db, api.SAMPLE, batch)
