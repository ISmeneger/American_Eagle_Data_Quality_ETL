"""Check completeness separately from price validity."""

import numpy as np
import pandas as pd
import pytest

from ae_etl.validation.completeness import missing_mask

pytestmark = [pytest.mark.unit, pytest.mark.dq]


@pytest.mark.smoke
def test_identifies_the_product_with_a_missing_price() -> None:
    products = pd.DataFrame(
        {"product_id": [1, 2, 3, 4], "price": [49.95, 69.95, np.nan, 24.95]},
        index=[10, 20, 30, 40],
    )
    missing = missing_mask(products["price"])

    assert products.loc[missing, "product_id"].tolist() == [3]


@pytest.mark.smoke
def test_zero_price_is_present() -> None:
    assert missing_mask(pd.Series([0])).tolist() == [False]


@pytest.mark.negative
@pytest.mark.parametrize(
    "value",
    [
        pytest.param(None, id="none"),
        pytest.param(np.nan, id="nan"),
        pytest.param(pd.NA, id="pandas-na"),
        pytest.param("", id="empty-string"),
        pytest.param(" \t ", id="whitespace"),
    ],
)
def test_missing_values_are_flagged(value: object) -> None:
    assert missing_mask(pd.Series([value], dtype=object)).tolist() == [True]


def test_completeness_does_not_validate_price_range() -> None:
    assert missing_mask(pd.Series([-1])).tolist() == [False]


def test_preserves_source_rows_and_input_values() -> None:
    values = pd.Series([" A ", " ", None, "NULL"], index=[7, 7, 8, 9], dtype="string")
    original = values.copy()
    expected = pd.Series([False, True, True, False], index=values.index)

    pd.testing.assert_series_equal(missing_mask(values), expected)
    pd.testing.assert_series_equal(values, original)


def test_empty_column_returns_an_empty_boolean_mask() -> None:
    result = missing_mask(pd.Series([], dtype="Float64"))
    pd.testing.assert_series_equal(result, pd.Series([], dtype=bool))
