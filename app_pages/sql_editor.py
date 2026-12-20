import sqlglot
import streamlit as st

from services.llm_service import LLMError
from services.schema_service import SchemaService
from services.sql_generator import QueryRunner
from ui.components import get_db, get_engine, get_settings, render_explanation, render_result, render_sql, status_badge

db = get_db()
settings = get_settings()

if "editor_sql_pending" in st.session_state:  # set by Ask AI / Query history
    st.session_state.sql_editor_text = st.session_state.pop("editor_sql_pending")
    st.session_state.pop("editor_run", None)
st.session_state.setdefault("sql_editor_text", "")

st.caption("Write or edit SQL and run it against your data. Only read-only SELECT queries are allowed; "
           f"results are capped at {settings.max_result_rows:,} rows and {settings.query_timeout_seconds}s.")


@st.cache_data(ttl=30, show_spinner=False)
def schema_reference() -> dict[str, list[tuple[str, str]]]:
    return {table: [(c.name, c.data_type) for c in columns] for table, columns in db.get_all_columns().items()}


editor_col, schema_col = st.columns([3, 1])

with schema_col:
    with st.container(border=True, height=520):
        st.markdown("**Schema**")
        reference = schema_reference()
        if not reference:
            st.caption("No tables yet.")
        for table, columns in reference.items():
            with st.expander(table, icon=":material/table:"):
                st.markdown("\n".join(f"- `{name}` <small>{dtype}</small>" for name, dtype in columns),
                            unsafe_allow_html=True)

with editor_col:
    st.text_area("SQL query", key="sql_editor_text", height=220,
                 placeholder="SELECT region, COUNT(*) AS customers FROM customers GROUP BY region ORDER BY customers DESC")
    with st.container(horizontal=True):
        run_clicked = st.button("Run query", type="primary", icon=":material/play_arrow:")
        validate_clicked = st.button("Validate", icon=":material/rule:")

        def format_sql() -> None:
            try:
                st.session_state.sql_editor_text = sqlglot.transpile(
                    st.session_state.sql_editor_text, read="postgres", write="postgres", pretty=True)[0]
            except sqlglot.errors.ParseError:
                st.session_state.editor_format_error = True

        st.button("Format", icon=":material/format_align_left:", on_click=format_sql)
        explain_clicked = st.button("Explain with AI", icon=":material/school:")

    if st.session_state.pop("editor_format_error", False):
        st.warning("Could not format: the SQL has a syntax error.", icon=":material/warning:")

    sql = st.session_state.sql_editor_text.strip()
    snapshot = SchemaService(db).get_snapshot(include_samples=False, include_counts=False)
    runner = QueryRunner(db, settings)

    if validate_clicked and sql:
        validation = runner.validator(snapshot).validate(sql)
        if validation.is_valid:
            st.success("The query is valid and read-only. Tables: " + ", ".join(f"`{t}`" for t in validation.tables),
                       icon=":material/check_circle:")
            st.caption("SQL that will be executed (row limit applied):")
            render_sql(validation.sql)
        else:
            for error in validation.errors:
                st.error(error, icon=":material/block:")

    if run_clicked:
        if not sql:
            st.warning("Enter a SQL query first.")
        else:
            with st.spinner("Running query…"):
                st.session_state.editor_run = runner.run(sql, snapshot, source="editor")

    if explain_clicked and sql:
        engine = get_engine(db)
        if engine is not None:
            with st.spinner("Explaining…"):
                try:
                    st.session_state.editor_explanation = (sql, engine.explain(sql))
                except LLMError as error:
                    st.error(str(error))

    explanation = st.session_state.get("editor_explanation")
    if explanation and explanation[0] == sql:
        with st.container(border=True):
            st.markdown("**:material/school: Query explanation**")
            render_explanation(explanation[1])

    run = st.session_state.get("editor_run")
    if run is not None:
        with st.container(border=True):
            if run.status != "success":
                status_badge(run.status)
            if run.status == "success":
                render_result(run.result, key="editor_result", file_stem="sql_editor_results")
            else:
                st.error(run.error or "Query failed.", icon=":material/error:")
                if run.validation and run.validation.warnings:
                    for warning in run.validation.warnings:
                        st.warning(warning)
