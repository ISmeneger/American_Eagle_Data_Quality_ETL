"""Completeness checks for required fields."""

import pandas as pd


def missing_mask(values: pd.Series) -> pd.Series:
    """Flag nulls and blank strings without changing the original row index.

    Zero and negative numbers are present. Range checks belong to validity rules.
    Literal strings such as "NULL" require a source-specific parsing policy.
    """
    is_blank = values.astype(object).map(lambda value: isinstance(value, str) and not value.strip())
    return (values.isna() | is_blank.astype(bool)).astype(bool)
