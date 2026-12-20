import pandas as pd
import plotly.express as px
import streamlit as st

from services.sample_data_service import load_sample_datasets, sample_files_available
from ui.components import get_db, refresh_data_caches
from utils.helpers import format_duration, format_number, truncate

db = get_db()

st.caption("Overview of your datasets, tables and AI query activity.")


@st.cache_data(ttl=30, show_spinner="Loading statistics…")
def load_stats() -> dict:
    stats = db.get_dashboard_stats()
    # Plain dicts only: cached values must stay picklable across module reloads.
    stats["tables"] = [{"table": t.name, "records": t.row_count, "columns": t.column_count} for t in stats["tables"]]
    return stats


@st.cache_data(ttl=30, show_spinner=False)
def load_recent_history() -> pd.DataFrame:
    return db.get_query_history(limit=10)


stats = load_stats()

with st.container(horizontal=True):
    st.metric("Datasets", stats["dataset_count"], border=True)
    st.metric("Database tables", stats["table_count"], border=True)
    st.metric("Total records", format_number(stats["total_records"]), border=True)
    st.metric("Queries executed", stats["query_count"], border=True)
    st.metric("Success rate", f"{stats['success_rate']:.0%}" if stats["success_rate"] is not None else "-", border=True)
    st.metric("Avg. execution time", format_duration(stats["avg_duration_ms"]), border=True)

if stats["table_count"] == 0:
    with st.container(border=True):
        st.subheader("Get started")
        st.write("Your database has no tables yet. Upload a CSV/Excel file, create a table manually, "
                 "or load the demo retail datasets (customers, orders, products, employees …).")
        with st.container(horizontal=True):
            if st.button("Load demo datasets", icon=":material/dataset:", type="primary",
                         disabled=not sample_files_available()):
                with st.spinner("Loading demo datasets…"):
                    loaded = load_sample_datasets(db)
                refresh_data_caches()
                st.toast(f"Loaded {len(loaded)} tables", icon=":material/check_circle:")
                st.rerun()
            st.page_link("app_pages/upload_dataset.py", label="Upload a dataset", icon=":material/upload_file:")
    st.stop()

left, right = st.columns(2)
with left:
    with st.container(border=True):
        st.markdown("**Records per table**")
        tables = pd.DataFrame(stats["tables"]).sort_values("records", ascending=True)
        figure = px.bar(tables, x="records", y="table", orientation="h", text_auto=",",
                        hover_data=["columns"])
        figure.update_layout(margin=dict(l=0, r=10, t=10, b=0), height=320, yaxis_title=None)
        st.plotly_chart(figure, key="records_per_table")

with right:
    with st.container(border=True):
        st.markdown("**Queries per day (last 30 days)**")
        per_day = stats["queries_per_day"]
        if per_day.empty:
            st.caption("No queries yet. Try **Ask AI**.")
        else:
            per_day = per_day.assign(day=pd.to_datetime(per_day["day"]).dt.strftime("%b %d"))
            figure = px.bar(per_day, x="day", y="queries", color="status",
                            color_discrete_map={"success": "#16A34A", "error": "#DC2626", "rejected": "#EA580C",
                                                "timeout": "#CA8A04"})
            figure.update_layout(margin=dict(l=0, r=10, t=10, b=0), height=320, xaxis_title=None,
                                 legend_title_text="", bargap=0.3, xaxis_type="category")
            st.plotly_chart(figure, key="queries_per_day")

with st.container(border=True):
    st.markdown("**Recent queries**")
    history = load_recent_history()
    if history.empty:
        st.caption("No queries yet.")
    else:
        recent = pd.DataFrame({
            "when": history["created_at"],
            "question / SQL": [truncate(q or s, 90) for q, s in zip(history["question"], history["executed_sql"])],
            "source": history["source"],
            "status": history["status"],
            "rows": history["row_count"],
            "time (ms)": history["duration_ms"].round(1),
        })
        st.dataframe(
            recent, hide_index=True,
            column_config={"when": st.column_config.DatetimeColumn(format="MMM DD, HH:mm"),
                           "rows": st.column_config.NumberColumn(format="%d")},
        )
        st.page_link("app_pages/query_history.py", label="Open query history", icon=":material/history:")
