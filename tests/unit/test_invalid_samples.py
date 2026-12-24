"""Verify the negative fixtures and the extraction boundary, before business validation."""

import csv
import json
from copy import deepcopy
from pathlib import Path
from shutil import copyfile, copytree

import allure
import pytest

from ae_etl.extract.reader import SourceError, read_batch

pytestmark = [
    pytest.mark.unit,
    pytest.mark.negative,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("Negative source samples"),
]

SAMPLES = Path(__file__).resolve().parents[2] / "data" / "samples"
VALID = SAMPLES / "valid"
INVALID = SAMPLES / "invalid"

# Source record numbers start at one. The CSV header is excluded.
# Each case describes the complete difference from the control delivery.
CASES = {
    "TC-02": ("orders.json", 2, "drop_status", {}),
    "TC-03": ("orders.json", 2, "update", {"status": None}),
    "TC-04": ("customers.csv", 3, "update", {"email": "   "}),
    "TC-05": ("order_items.json", 2, "update", {"quantity": True}),
    "TC-06": ("products.csv", 4, "update", {"price": "59.951"}),
    "TC-07": ("inventory.csv", 2, "update", {"stock_quantity": "-1"}),
    "TC-08": ("customers.csv", 3, "update", {"email": " DEMO.SAM@example.test "}),
    "TC-09": ("inventory.csv", 2, "update", {"size": "M"}),
    "TC-10": ("order_items.json", 1, "append_copy", {"order_id": 9999}),
    "TC-11": ("order_items.json", 3, "delete", {}),
    "TC-12": ("orders.json", 1, "update", {"declared_total": "99.84"}),
    "TC-13": ("orders.json", 3, "update", {"declared_total": "74.94"}),
    "TC-14": ("order_items.json", 2, "update", {"quantity": 0, "unit_price": "-1.00"}),
    "TC-19": ("order_items.json", 1, "append_copy", {}),
}


def read_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as stream:
        if path.suffix == ".csv":
            return list(csv.DictReader(stream, strict=True))
        return json.load(stream)


def canonical(rows: list[dict]) -> str:
    """Keep JSON true distinct from 1 and preserve string whitespace."""
    return json.dumps(rows, sort_keys=True, allow_nan=False)


@allure.story("Isolated mutations")
@allure.title("{case_id} | Verify input change and reader behavior")
@pytest.mark.parametrize("case_id", CASES)
def test_invalid_sample(case_id: str, tmp_path: Path) -> None:
    name, number, operation, changes = CASES[case_id]
    with allure.step("Build a private six-file delivery"):
        folder = INVALID / case_id
        assert list(folder.iterdir()) == [folder / name]
        delivery = copytree(VALID, tmp_path / "delivery")
        copyfile(folder / name, delivery / name)

    with allure.step("Compare all records against the intended change"):
        original = read_rows(VALID / name)
        expected = deepcopy(original)
        row = expected[number - 1]
        if operation == "drop_status":
            del row["status"]
        elif operation == "delete":
            expected.pop(number - 1)
        elif operation == "append_copy":
            expected.append({**row, **changes})
        else:
            assert operation == "update"
            row.update(changes)
        assert canonical(expected) != canonical(original)
        assert canonical(read_rows(delivery / name)) == canonical(expected)

    with allure.step("Stop only for structural errors and retain other raw values"):
        if case_id == "TC-02":
            with pytest.raises(
                SourceError, match=r"orders\.json: record 2: missing=\['status'\], extra=0"
            ):
                read_batch(delivery)
            return
        batch = read_batch(delivery)
        assert len(batch) == 6
        assert sum(map(len, batch.values())) == 24 + len(expected) - len(original)
        assert canonical([record.values for record in batch[name]]) == canonical(expected)
