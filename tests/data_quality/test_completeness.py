"""Check completeness separately from price validity."""

import allure
import numpy as np
import pandas as pd
import pytest

from ae_etl.validation.completeness import missing_mask

pytestmark = [
    pytest.mark.unit,
    pytest.mark.dq,
    allure.epic("Data Quality and ETL Testing"),
    allure.feature("Data completeness"),
]


@allure.story("Product price completeness")
@allure.title("Identify a product with a missing price")
@allure.severity(allure.severity_level.CRITICAL)
@pytest.mark.smoke
def test_identifies_the_product_with_a_missing_price() -> None:
    """Verify that a product with a missing price is identified correctly."""

    with allure.step("Prepare a product dataset with one missing price"):
        products = pd.DataFrame(
            {"product_id": [1, 2, 3, 4], "price": [49.95, 69.95, np.nan, 24.95]},
            index=[10, 20, 30, 40],
        )

        allure.attach(
            products.to_csv(index=True, index_label="row_index"),
            name="Source product dataset",
            attachment_type=allure.attachment_type.CSV,
        )

    with allure.step("Detect missing product prices"):
        missing = missing_mask(products["price"])
        missing_products = products.loc[missing, "product_id"].tolist()

        allure.attach(
            str(missing_products),
            name="Product IDs with missing prices",
            attachment_type=allure.attachment_type.TEXT,
        )

    with allure.step("Verify that only product ID 3 has a missing price"):
        assert missing_products == [3]


@allure.story("Product price completeness")
@allure.title("Verify that a zero price is treated as a present value")
@allure.severity(allure.severity_level.CRITICAL)
@pytest.mark.smoke
def test_zero_price_is_present() -> None:
    """Verify that zero is recognized as a present value."""
    assert missing_mask(pd.Series([0])).tolist() == [False]


@allure.story("Missing value detection")
@allure.title("Detect a missing value represented by {param_id}")
@allure.severity(allure.severity_level.CRITICAL)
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
    """Verify detection of different representations of missing values."""
    assert missing_mask(pd.Series([value], dtype=object)).tolist() == [True]


@allure.story("Validation rule separation")
@allure.title("Verify that completeness accepts a negative price as present")
@allure.severity(allure.severity_level.NORMAL)
def test_completeness_does_not_validate_price_range() -> None:
    """Verify that price range validation is independent of completeness."""
    assert missing_mask(pd.Series([-1])).tolist() == [False]


@allure.story("Source data integrity")
@allure.title("Preserve source values and duplicate row indexes")
@allure.severity(allure.severity_level.CRITICAL)
def test_preserves_source_rows_and_input_values() -> None:
    """Verify that completeness validation preserves the original dataset."""

    with allure.step("Prepare source values with duplicate indexes"):
        values = pd.Series([" A ", " ", None, "NULL"], index=[7, 7, 8, 9], dtype="string")
        original = values.copy()
        expected = pd.Series([False, True, True, False], index=values.index)

    with allure.step("Verify the missing value mask and row indexes"):
        pd.testing.assert_series_equal(missing_mask(values), expected)

    with allure.step("Verify that the original values remain unchanged"):
        pd.testing.assert_series_equal(values, original)


@allure.story("Empty dataset handling")
@allure.title("Return an empty boolean mask for an empty column")
@allure.severity(allure.severity_level.NORMAL)
def test_empty_column_returns_an_empty_boolean_mask() -> None:
    """Verify completeness validation for an empty nullable numeric column."""
    result = missing_mask(pd.Series([], dtype="Float64"))
    pd.testing.assert_series_equal(result, pd.Series([], dtype=bool))
