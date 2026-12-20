"""Chart recommendation and Plotly figure building for query results."""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go

CHART_LABELS = {
    "kpi": "KPI cards",
    "bar": "Bar chart",
    "line": "Line chart",
    "pie": "Pie chart",
    "scatter": "Scatter plot",
    "table": "Table only",
}
MAX_BAR_CATEGORIES = 30
MAX_PIE_SLICES = 8


@dataclass
class ChartRecommendation:
    recommended: str
    options: list[str]
    x: str | None = None
    y: list[str] = field(default_factory=list)
    color: str | None = None
    reason: str = ""


def _is_numeric(series: pd.Series) -> bool:
    return pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series)


def _is_temporal(series: pd.Series) -> bool:
    if pd.api.types.is_datetime64_any_dtype(series):
        return True
    if series.dtype == object:
        sample = series.dropna().head(20)
        return not sample.empty and all(hasattr(v, "year") and hasattr(v, "month") for v in sample)
    return False


def classify_columns(df: pd.DataFrame) -> dict[str, list[str]]:
    numeric, temporal, categorical = [], [], []
    for column in df.columns:
        series = df[column]
        if _is_temporal(series):
            temporal.append(column)
        elif _is_numeric(series):
            # Integer id columns behave like categories, not measures.
            if column.lower().endswith("_id") or column.lower() == "id":
                categorical.append(column)
            else:
                numeric.append(column)
        else:
            categorical.append(column)
    return {"numeric": numeric, "temporal": temporal, "categorical": categorical}


def recommend_chart(df: pd.DataFrame, hint: str | None = None) -> ChartRecommendation:
    """Pick a sensible default chart from the shape of the result (and the model's hint)."""
    if df is None or df.empty:
        return ChartRecommendation("table", ["table"], reason="No rows to chart.")

    kinds = classify_columns(df)
    numeric, temporal, categorical = kinds["numeric"], kinds["temporal"], kinds["categorical"]
    options: list[str] = []

    if len(df) == 1 and numeric:
        options.append("kpi")
    if temporal and numeric:
        options.append("line")
    if (categorical or temporal) and numeric:
        options.append("bar")
    if categorical and len(numeric) >= 1 and df[categorical[0]].nunique() <= MAX_PIE_SLICES and (df[numeric[0]] >= 0).all():
        options.append("pie")
    if len(numeric) >= 2:
        options.append("scatter")
    options.append("table")

    x = temporal[0] if temporal else (categorical[0] if categorical else (numeric[0] if len(numeric) >= 2 else None))
    y = [c for c in numeric if c != x]
    color = categorical[0] if temporal and categorical else None

    if hint in options and hint != "table":
        recommended = hint
    elif "kpi" in options:
        recommended = "kpi"
    elif "line" in options:
        recommended = "line"
    elif "bar" in options:
        recommended = "bar"
    elif "scatter" in options:
        recommended = "scatter"
    else:
        recommended = "table"

    if recommended == "scatter":
        x, y = numeric[0], numeric[1:2]
        color = categorical[0] if categorical else None

    reasons = {
        "kpi": "Single-row numeric result: shown as headline numbers.",
        "line": f"'{x}' is a time dimension, so a line chart shows the trend.",
        "bar": f"Compares {', '.join(y[:2]) or 'values'} across '{x}'.",
        "pie": f"Share of total across {df[x].nunique() if x else 0} categories.",
        "scatter": "Two numeric measures: a scatter plot shows their relationship.",
        "table": "No numeric measure to plot.",
    }
    return ChartRecommendation(recommended, options, x, y, color, reasons[recommended])


def build_figure(df: pd.DataFrame, chart_type: str, x: str | None, y: list[str],
                 color: str | None = None, title: str | None = None) -> go.Figure | None:
    """Build a Plotly figure; returns None for 'table' / 'kpi' or when columns are missing."""
    if chart_type in {"table", "kpi"} or df.empty or not x or not y:
        return None
    data = df.copy()
    if chart_type == "bar":
        if not _is_temporal(data[x]) and data[x].nunique() > MAX_BAR_CATEGORIES:
            data = data.nlargest(MAX_BAR_CATEGORIES, y[0])
        if len(y) == 1:
            figure = px.bar(data, x=x, y=y[0], color=color, title=title, text_auto=".3s")
        else:
            long = data.melt(id_vars=[x], value_vars=y, var_name="measure", value_name="value")
            figure = px.bar(long, x=x, y="value", color="measure", barmode="group", title=title)
    elif chart_type == "line":
        data = data.sort_values(x)
        if len(y) == 1:
            figure = px.line(data, x=x, y=y[0], color=color, markers=True, title=title)
        else:
            long = data.melt(id_vars=[x], value_vars=y, var_name="measure", value_name="value")
            figure = px.line(long, x=x, y="value", color="measure", markers=True, title=title)
    elif chart_type == "pie":
        data = data.nlargest(MAX_PIE_SLICES, y[0])
        figure = px.pie(data, names=x, values=y[0], hole=0.45, title=title)
        figure.update_traces(textposition="inside", textinfo="percent+label")
    elif chart_type == "scatter":
        hover = [c for c in data.columns if c not in {x, y[0]}][:3]
        figure = px.scatter(data, x=x, y=y[0], color=color, hover_data=hover or None, title=title)
    else:
        return None
    figure.update_layout(margin=dict(l=10, r=10, t=40 if title else 10, b=10), legend_title_text="",
                         hovermode="closest" if chart_type in {"scatter", "pie"} else "x unified")
    return figure


def kpi_values(df: pd.DataFrame) -> list[tuple[str, float]]:
    """(label, value) pairs for a single-row result's numeric columns."""
    if df.empty:
        return []
    row = df.iloc[0]
    numeric = classify_columns(df)["numeric"]
    return [(column.replace("_", " ").capitalize(), row[column]) for column in numeric]
