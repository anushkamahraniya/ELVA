"""Streamlit glue shared by all pages: cached services, settings and result rendering."""

from __future__ import annotations

import dataclasses
from typing import Any

import pandas as pd
import streamlit as st

from config import Settings, load_settings
from services.database_service import DatabaseError, DatabaseService, QueryResult
from services.llm_service import LLMError, OpenAILLM
from services.sql_generator import TextToSQLEngine
from services.visualization_service import CHART_LABELS, build_figure, kpi_values, recommend_chart
from utils.helpers import dataframe_to_csv_bytes, dataframe_to_excel_bytes, format_duration

OVERRIDABLE_SETTINGS = ("openai_model", "max_result_rows", "query_timeout_seconds", "share_sample_values",
                        "max_repair_attempts")


# ---------------------------------------------------------------- settings
def get_settings() -> Settings:
    """Settings from env/secrets with this session's overrides from the Settings page."""
    settings = load_settings()
    overrides = {k: v for k, v in st.session_state.get("settings_overrides", {}).items() if k in OVERRIDABLE_SETTINGS}
    return dataclasses.replace(settings, **overrides) if overrides else settings


def set_setting_override(name: str, value: Any) -> None:
    st.session_state.setdefault("settings_overrides", {})[name] = value


# ---------------------------------------------------------------- services
@st.cache_resource(show_spinner=False)
def _database(database_url: str, readonly_url: str | None, data_schema: str, meta_schema: str,
              _settings: Settings) -> DatabaseService:
    db = DatabaseService(_settings)
    db.initialize()
    return db


def get_db(stop_on_error: bool = True) -> DatabaseService | None:
    """Return the shared DatabaseService, or show a setup message and stop the page."""
    settings = get_settings()
    if not settings.database_url:
        if stop_on_error:
            st.error("**Database not configured.** Set `DATABASE_URL` in `.env` or Streamlit secrets, then reload.",
                     icon=":material/database:")
            st.code("DATABASE_URL=postgresql://user:password@localhost:5432/text2sql", language="bash")
            st.stop()
        return None
    try:
        return _database(settings.database_url, settings.readonly_database_url, settings.data_schema,
                         settings.meta_schema, settings)
    except DatabaseError as error:
        _database.clear()
        if stop_on_error:
            st.error(f"**Database connection failed.** {error}", icon=":material/error:")
            st.caption("Check that PostgreSQL is running and DATABASE_URL is correct, then reload the page.")
            st.stop()
        return None


@st.cache_resource(show_spinner=False)
def _llm(api_key: str, model: str, base_url: str | None) -> OpenAILLM:
    # Local models (Ollama) can take a minute+ to load on the first request.
    return OpenAILLM(api_key, model, base_url=base_url, timeout_seconds=300 if base_url else 60)


def get_engine(db: DatabaseService) -> TextToSQLEngine | None:
    """Text-to-SQL engine, or None (with an explanatory message) when no API key is set."""
    settings = get_settings()
    if not settings.openai_api_key:
        st.warning("**AI API key missing.** Set `OPENAI_API_KEY` in `.env` or Streamlit secrets to enable AI "
                   "features (free options such as Groq or Gemini work too, see the README). "
                   "You can still use the SQL editor.", icon=":material/key_off:")
        return None
    try:
        llm = _llm(settings.openai_api_key, settings.openai_model, settings.openai_base_url)
    except LLMError as error:
        st.error(str(error))
        return None
    return TextToSQLEngine(db, llm, settings)


def refresh_data_caches() -> None:
    """Call after any change to tables so cached listings are rebuilt."""
    st.cache_data.clear()


# --------------------------------------------------------------- rendering
def render_sql(sql: str) -> None:
    st.code(sql, language="sql", wrap_lines=True)


def render_result(result: QueryResult, *, key: str, chart_hint: str | None = None,
                  file_stem: str = "query_results") -> None:
    """Results table + recommended chart + CSV/Excel download."""
    df = result.dataframe
    with st.container(horizontal=True, vertical_alignment="center"):
        st.badge(f"{result.row_count:,} rows", icon=":material/table_rows:", color="blue")
        st.badge(format_duration(result.duration_ms), icon=":material/timer:", color="gray")
        if result.truncated:
            st.badge(f"Truncated to {result.row_count:,} rows", icon=":material/warning:", color="orange")

    if df.empty:
        st.info("The query ran successfully but returned no rows.", icon=":material/info:")
        return

    recommendation = recommend_chart(df, chart_hint)
    if len(recommendation.options) > 1:
        chart_type = st.segmented_control(
            "Visualization", recommendation.options, default=recommendation.recommended, required=True,
            format_func=lambda o: CHART_LABELS.get(o, o), key=f"{key}_chart_type",
        )
        _render_chart(df, chart_type, recommendation, key)

    st.dataframe(df, hide_index=True, height=min(400, 38 + 35 * len(df)))
    with st.container(horizontal=True):
        st.download_button("CSV", dataframe_to_csv_bytes(df), f"{file_stem}.csv", "text/csv",
                           icon=":material/download:", key=f"{key}_csv")
        st.download_button("Excel", dataframe_to_excel_bytes(df), f"{file_stem}.xlsx",
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                           icon=":material/download:", key=f"{key}_xlsx")


def _render_chart(df: pd.DataFrame, chart_type: str, recommendation, key: str) -> None:
    if chart_type == "table":
        return
    if chart_type == "kpi":
        values = kpi_values(df)
        with st.container(horizontal=True):
            for label, value in values[:6]:
                st.metric(label, f"{value:,.2f}" if isinstance(value, float) else f"{value:,}", border=True)
        return

    columns = list(df.columns)
    numeric_columns = [c for c in columns if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])]
    default_x = recommendation.x if recommendation.x in columns else columns[0]
    default_y = [c for c in recommendation.y if c in numeric_columns] or numeric_columns[:1]
    if chart_type == "scatter" and len(numeric_columns) >= 2:
        default_x = recommendation.x if recommendation.x in numeric_columns else numeric_columns[0]
        default_y = [c for c in numeric_columns if c != default_x][:1]

    with st.popover("Customize chart", icon=":material/tune:"):
        x = st.selectbox("X axis", columns, index=columns.index(default_x), key=f"{key}_x")
        y_options = [c for c in numeric_columns if c != x]
        y = st.multiselect("Y axis", y_options, default=[c for c in default_y if c in y_options] or y_options[:1],
                           key=f"{key}_y", max_selections=1 if chart_type in {"pie", "scatter"} else 4)
        color_options = [None] + [c for c in columns if c not in {x, *y}]
        color = st.selectbox("Color by", color_options, format_func=lambda c: c or "None",
                             index=color_options.index(recommendation.color) if recommendation.color in color_options else 0,
                             key=f"{key}_color", disabled=chart_type == "pie")
    figure = build_figure(df, chart_type, x, y, color=None if chart_type == "pie" else color)
    if figure is None:
        st.caption("Select at least one numeric column for the Y axis.")
    else:
        st.plotly_chart(figure, key=f"{key}_figure")


def render_explanation(explanation: dict[str, Any]) -> None:
    """Render the structured AI explanation of a query."""
    st.markdown(f"**Summary.** {explanation.get('summary', '')}")
    steps = explanation.get("steps") or []
    if steps:
        st.markdown("**How the database runs it**\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1)))
    tables = explanation.get("tables") or []
    if tables:
        st.markdown("**Tables involved**\n" + "\n".join(f"- `{t['name']}`: {t['role']}" for t in tables))
    for label, field in (("Joins", "joins"), ("Grouping and aggregation", "aggregations"),
                         ("Filters and sorting", "filters_and_sorting"), ("Reading the results", "interpretation")):
        if explanation.get(field):
            st.markdown(f"**{label}.** {explanation[field]}")


def status_badge(status: str) -> None:
    colors = {"success": "green", "error": "red", "rejected": "orange", "timeout": "orange", "unanswerable": "gray"}
    icons = {"success": ":material/check_circle:", "error": ":material/error:", "rejected": ":material/block:",
             "timeout": ":material/timer_off:", "unanswerable": ":material/help:"}
    st.badge(status.capitalize(), color=colors.get(status, "gray"), icon=icons.get(status))
