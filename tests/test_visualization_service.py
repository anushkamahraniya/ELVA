"""Chart recommendation tests."""

from datetime import date

import pandas as pd

from services.visualization_service import build_figure, kpi_values, recommend_chart


def test_single_row_numeric_is_kpi():
    df = pd.DataFrame({"total_revenue": [1234.5], "orders": [10]})
    assert recommend_chart(df).recommended == "kpi"
    assert kpi_values(df) == [("Total revenue", 1234.5), ("Orders", 10)]


def test_time_series_is_line():
    df = pd.DataFrame({"month": [date(2024, m, 1) for m in range(1, 7)], "revenue": [1, 2, 3, 4, 5, 6]})
    recommendation = recommend_chart(df)
    assert recommendation.recommended == "line" and recommendation.x == "month"
    assert build_figure(df, "line", "month", ["revenue"]) is not None


def test_category_vs_measure_is_bar_with_pie_option():
    df = pd.DataFrame({"region": ["N", "S", "E", "W"], "sales": [10.0, 20.0, 5.0, 7.0]})
    recommendation = recommend_chart(df)
    assert recommendation.recommended == "bar" and "pie" in recommendation.options
    assert recommend_chart(df, hint="pie").recommended == "pie"


def test_two_measures_offer_scatter():
    df = pd.DataFrame({"product": list("abcdefghijk"), "price": range(11), "units": range(11, 0, -1)})
    assert "scatter" in recommend_chart(df).options
    assert recommend_chart(df, hint="scatter").x == "price"


def test_text_only_and_empty_results_are_tables():
    assert recommend_chart(pd.DataFrame({"name": ["a", "b"]})).recommended == "table"
    assert recommend_chart(pd.DataFrame()).recommended == "table"


def test_id_columns_are_not_treated_as_measures():
    df = pd.DataFrame({"customer_id": [1, 2, 3], "spent": [5.0, 6.0, 7.0]})
    recommendation = recommend_chart(df)
    assert recommendation.x == "customer_id" and recommendation.y == ["spent"]
