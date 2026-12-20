import streamlit as st

from config import mask_database_url
from services.llm_service import LLMError, OpenAILLM
from services.sample_data_service import load_sample_datasets, sample_files_available
from services.schema_service import SchemaService
from ui.components import get_db, get_settings, refresh_data_caches, set_setting_override

settings = get_settings()
db = get_db()

st.caption("Connection status, AI behaviour and query limits. Credentials come from environment variables or "
           "Streamlit secrets and are never shown in full. Changes below apply to your current session.")

connection_col, ai_col = st.columns(2)

with connection_col:
    with st.container(border=True):
        st.markdown("**:material/database: Database**")
        ok, message = db.test_connection()
        (st.success if ok else st.error)(message)
        st.caption(f"Admin connection: `{mask_database_url(settings.database_url)}`")
        ro_ok, ro_message = db.test_readonly_connection()
        (st.success if ro_ok else st.warning)(ro_message)
        if settings.readonly_database_url:
            st.caption(f"Query connection: `{mask_database_url(settings.readonly_database_url)}`")
        st.caption(f"Data schema `{settings.data_schema}` · metadata schema `{settings.meta_schema}`")

with ai_col:
    with st.container(border=True):
        st.markdown("**:material/auto_awesome: AI provider**")
        st.caption(f"Endpoint: `{settings.openai_base_url or 'OpenAI (default)'}`")
        if settings.openai_api_key:
            key = settings.openai_api_key
            st.success(f"API key configured (`{key[:3]}…{key[-4:]}`)")
        else:
            st.error("OPENAI_API_KEY is not set: AI features are disabled.")

        model_options = st.session_state.get("available_models") or []
        model = st.text_input("Model", value=settings.openai_model,
                              help="Any chat model that supports Structured Outputs (JSON schema).")
        if model_options:
            picked = st.selectbox("Available models", [""] + model_options,
                                  format_func=lambda m: m or "Pick from your account…")
            if picked:
                model = picked
        if model != settings.openai_model:
            set_setting_override("openai_model", model)
            st.toast(f"Model set to {model}")
        if st.button("Test connection / list models", icon=":material/network_check:",
                     disabled=not settings.openai_api_key):
            try:
                with st.spinner("Contacting the AI provider…"):
                    models = OpenAILLM(settings.openai_api_key, model, base_url=settings.openai_base_url).list_models()
                st.session_state.available_models = (models if settings.openai_base_url
                                                     else [m for m in models if m.startswith(("gpt", "o"))])
                st.success(f"Connected. {len(models)} models available.")
                st.rerun()
            except LLMError as error:
                st.error(str(error))

with st.container(border=True):
    st.markdown("**:material/tune: Query behaviour**")
    c1, c2, c3 = st.columns(3)
    max_rows = c1.number_input("Max result rows", 10, 50_000, settings.max_result_rows, step=100)
    timeout = c2.number_input("Query timeout (seconds)", 1, 300, settings.query_timeout_seconds)
    repairs = c3.number_input("AI self-correction attempts", 0, 5, settings.max_repair_attempts,
                              help="How many times the AI may fix a query that failed validation or execution.")
    share = st.toggle(
        "Share example values of categorical columns with the AI", value=settings.share_sample_values,
        help="Helps the AI match filters like region = 'North'. Only low-cardinality text columns whose names "
             "don't look sensitive (names, emails, phones, addresses …) are shared. No rows are ever sent.",
    )
    for name, value in (("max_result_rows", int(max_rows)), ("query_timeout_seconds", int(timeout)),
                        ("max_repair_attempts", int(repairs)), ("share_sample_values", bool(share))):
        if getattr(settings, name) != value:
            set_setting_override(name, value)

with st.container(border=True):
    st.markdown("**:material/build: Data and maintenance**")
    with st.container(horizontal=True):
        if st.button("Load demo datasets", icon=":material/dataset:", disabled=not sample_files_available(),
                     help="Creates/replaces customers, orders, order_items, products, employees, departments."):
            with st.spinner("Loading demo datasets…"):
                loaded = load_sample_datasets(db)
            refresh_data_caches()
            st.success("Loaded " + ", ".join(f"{t} ({n:,})" for t, n in loaded.items()))
        if st.button("Re-detect relationships", icon=":material/link:"):
            found = SchemaService(db).detect_relationships(persist=True)
            st.success(f"{len(found)} relationship(s) detected.")

        @st.dialog("Clear query history")
        def confirm_clear() -> None:
            st.write("This deletes all recorded queries. Tables and data are not affected.")
            if st.button("Delete history", type="primary", icon=":material/delete:"):
                db.clear_query_history()
                refresh_data_caches()
                st.rerun()

        if st.button("Clear query history", icon=":material/delete_sweep:"):
            confirm_clear()
