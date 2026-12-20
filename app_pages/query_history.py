import pandas as pd
import streamlit as st

from ui.components import get_db, render_sql, status_badge
from utils.helpers import format_duration, truncate

db = get_db()

st.caption("Every question and SQL query is recorded with its status and execution time. Select a row to "
           "inspect it, re-run it in the SQL editor or ask it again.")

with st.container(horizontal=True, vertical_alignment="bottom"):
    search = st.text_input("Search", placeholder="Search questions and SQL", icon=":material/search:")
    status = st.selectbox("Status", ["All", "success", "error", "rejected", "timeout"])
    source = st.selectbox("Source", ["All", "ai", "editor"], format_func=lambda s: {"ai": "Ask AI", "editor": "SQL editor"}.get(s, s))

history = db.get_query_history(limit=500, status=None if status == "All" else status,
                               source=None if source == "All" else source, search=search or None)

if history.empty:
    st.info("No queries match. Ask a question on the **Ask AI** page to get started.", icon=":material/info:")
    st.stop()

table = pd.DataFrame({
    "when": history["created_at"],
    "question": [truncate(q, 70) if q else "—" for q in history["question"]],
    "sql": [truncate(s, 70) for s in history["executed_sql"].fillna("")],
    "source": history["source"].map({"ai": "Ask AI", "editor": "SQL editor"}),
    "status": history["status"],
    "rows": history["row_count"],
    "duration_ms": history["duration_ms"],
})
event = st.dataframe(
    table, hide_index=True, on_select="rerun", selection_mode="single-row", key="history_table", height=380,
    column_config={
        "when": st.column_config.DatetimeColumn("When", format="MMM DD, YYYY HH:mm:ss"),
        "rows": st.column_config.NumberColumn("Rows", format="%d"),
        "duration_ms": st.column_config.NumberColumn("Duration (ms)", format="%.1f"),
    },
)

if not event.selection.rows:
    st.caption(f"{len(history)} queries shown.")
    st.stop()

row = history.iloc[event.selection.rows[0]]
with st.container(border=True):
    with st.container(horizontal=True, vertical_alignment="center"):
        status_badge(row["status"])
        st.caption(f"{row['created_at']:%Y-%m-%d %H:%M:%S} · {format_duration(row['duration_ms'])}"
                   + (f" · {int(row['row_count'])} rows" if pd.notna(row["row_count"]) else "")
                   + (f" · {row['model']}" if row["model"] else ""))
    if row["question"]:
        st.markdown(f"**Question:** {row['question']}")
    if row["explanation"]:
        st.write(row["explanation"])
    sql = row["executed_sql"] or row["generated_sql"]
    if sql:
        render_sql(sql)
    if row["error_message"]:
        st.error(row["error_message"], icon=":material/error:")
    with st.container(horizontal=True):
        if sql and st.button("Open in SQL editor", icon=":material/edit:"):
            st.session_state.editor_sql_pending = row["generated_sql"] or sql
            st.switch_page("app_pages/sql_editor.py")
        if row["question"] and st.button("Ask again", icon=":material/auto_awesome:"):
            st.session_state.chat = []
            st.session_state.ask_again = row["question"]
            st.switch_page("app_pages/ask_ai.py")
