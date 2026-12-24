"""DQ-002: evaluate every required field in a structurally valid v1 delivery."""

from dataclasses import dataclass
from typing import ClassVar

import pandas as pd

from ae_etl.extract.reader import FIELDS, SourceRecord
from ae_etl.validation.completeness import missing_mask


@dataclass(frozen=True, slots=True)
class MissingField:
    """One audit reason, without the original field value."""

    record_number: int
    field_name: str
    reason: ClassVar[str] = "Required value is missing"


@dataclass(frozen=True, slots=True)
class CompletenessResult:
    """Rule-level counts per file. Final acceptance depends on the remaining rules."""

    source_file: str
    checked_count: int
    violations: tuple[MissingField, ...]
    rule_code: ClassVar[str] = "DQ-002"

    @property
    def failed_count(self) -> int:
        return len({issue.record_number for issue in self.violations})


def validate_required_fields(
    batch: dict[str, list[SourceRecord]],
) -> dict[str, CompletenessResult]:
    """Check read_batch output without modifying source records or writing to the database.

    Input must already satisfy the source structure contract. Keep results for empty
    files and distinguish missing values from missing keys and invalid types.
    """
    if batch.keys() != FIELDS.keys():
        raise ValueError("Expected all six source files")

    results = {}
    for name, fields in FIELDS.items():
        rows = batch[name]
        seen = set()
        for row in rows:
            if row.source_file != name or row.record_number < 1 or row.record_number in seen:
                raise ValueError(f"{name}: invalid source record identity")
            if row.values.keys() != set(fields):
                raise ValueError(f"{name}: unexpected fields at record {row.record_number}")
            seen.add(row.record_number)

        issues = []
        for field in fields:
            values = pd.Series([row.values[field] for row in rows], dtype=object)
            for row, missing in zip(rows, missing_mask(values), strict=True):
                if missing:
                    issues.append(MissingField(row.record_number, field))
        results[name] = CompletenessResult(name, len(rows), tuple(issues))
    return results
