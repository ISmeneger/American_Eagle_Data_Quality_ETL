"""Contract tests for file extraction without a database."""

import json
from decimal import Decimal
from pathlib import Path
from shutil import copytree

import allure
import pytest

from ae_etl.extract.reader import SourceError, read_batch

pytestmark = [
    pytest.mark.unit,
    pytest.mark.schema,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("Source extraction"),
]

SAMPLE = Path(__file__).resolve().parents[2] / "data" / "samples" / "valid"
COUNTS = {
    "customers.csv": 3,
    "categories.csv": 3,
    "products.csv": 5,
    "inventory.csv": 6,
    "orders.json": 3,
    "order_items.json": 4,
}


@pytest.fixture
def delivery(tmp_path: Path) -> Path:
    """Keep all mutations in a disposable copy."""
    return copytree(SAMPLE, tmp_path / "delivery")


@allure.story("Control batch")
@allure.title("Read 24 records and restart numbering for each file")
@pytest.mark.smoke
def test_control_batch():
    with allure.step("Read the committed CSV and JSON samples"):
        batch = read_batch(SAMPLE)
        counts = {name: len(rows) for name, rows in batch.items()}
        allure.attach(
            json.dumps(counts, indent=2),
            name="Record counts",
            attachment_type=allure.attachment_type.JSON,
        )
    assert counts == COUNTS
    for name, records in batch.items():
        assert [(r.source_file, r.record_number) for r in records] == [
            (name, n) for n in range(1, COUNTS[name] + 1)
        ]
    assert batch["inventory.csv"][2].values["size"] == "32"
    assert batch["products.csv"][3].values["is_active"] == "false"
    assert batch["orders.json"][0].values["order_id"] == 1001
    assert batch["orders.json"][0].values["declared_total"] == "99.85"


@allure.story("File availability")
@allure.title("Reject delivery without {name}")
@pytest.mark.negative
@pytest.mark.parametrize("name", COUNTS)
def test_missing_file(delivery, name):
    (delivery / name).unlink()
    with pytest.raises(SourceError, match="cannot read file") as error:
        read_batch(delivery)
    assert name in str(error.value)


@allure.story("CSV structure")
@allure.title("Reject invalid CSV input ({param_id})")
@pytest.mark.negative
@pytest.mark.parametrize(
    "content,reason",
    [
        (b"", "header"),
        (b"email,customer_id\n", "header"),
        (b"customer_id,email,email\n", "header"),
        (b"customer_id,email\n1\n", "record 1"),
        (b"customer_id,email\n1,a,b\n", "record 1"),
        (b'customer_id,email\n1,"open\n', "malformed CSV"),
        (b"\xff", "invalid UTF-8"),
        (b"\xef\xbb\xbfcustomer_id,email\n", "BOM"),
        (b"customer_id,email\r\n", "LF"),
    ],
    ids=["empty", "order", "duplicate", "short", "wide", "quote", "encoding", "bom", "crlf"],
)
def test_invalid_csv(delivery, content, reason):
    (delivery / "customers.csv").write_bytes(content)
    with pytest.raises(SourceError, match=reason):
        read_batch(delivery)


@allure.story("JSON structure")
@allure.title("Reject invalid JSON input ({param_id})")
@pytest.mark.negative
@pytest.mark.parametrize(
    "content,reason",
    [
        ("[", "invalid JSON"),
        ("{}", "array"),
        ("[null]", "object"),
        ('[{"order_id":1,"order_id":2}]', "duplicate key"),
        ("[NaN]", "invalid JSON"),
        ("[{}]", "declared_total"),
        (
            '[{"order_id":1,"customer_id":2,"status":"","created_at":"","declared_total":"","x":1}]',
            "extra=1",
        ),
    ],
    ids=["syntax", "root", "element", "duplicate", "nan", "missing", "extra"],
)
def test_invalid_json(delivery, content, reason):
    (delivery / "orders.json").write_bytes(content.encode())
    with pytest.raises(SourceError, match=reason):
        read_batch(delivery)


@allure.story("Value preservation")
@allure.title("Preserve CSV blanks, duplicate IDs, quotes and leading zeros")
def test_preserve_csv(delivery):
    (delivery / "categories.csv").write_bytes(
        b'category_id,name\n001,"A, ""B"""\n001,NULL\n002,  \n003,\n'
    )
    rows = read_batch(delivery)["categories.csv"]
    assert [r.values["name"] for r in rows] == ['A, "B"', "NULL", "  ", ""]
    assert [r.values["category_id"] for r in rows] == ["001", "001", "002", "003"]


@allure.story("Value preservation")
@allure.title("Keep explicit JSON null and preserve decimal precision for later validation")
def test_preserve_json(delivery):
    (delivery / "order_items.json").write_bytes(
        b'[{"unit_price":0.1234567890123456789,"quantity":null,"sku":"001","order_id":1}]'
    )
    row = read_batch(delivery)["order_items.json"][0]
    assert row.values == {
        "order_id": 1,
        "sku": "001",
        "quantity": None,
        "unit_price": Decimal("0.1234567890123456789"),
    }


@allure.story("Empty sources")
@allure.title("Keep empty files with valid structure visible in the delivery")
def test_empty_sources(delivery):
    (delivery / "customers.csv").write_bytes(b"customer_id,email\n")
    (delivery / "orders.json").write_bytes(b"[]")
    batch = read_batch(delivery)
    assert batch["customers.csv"] == batch["orders.json"] == []
