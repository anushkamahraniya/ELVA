import streamlit as st

from ui.components import get_db

db = get_db()

EXAMPLES = [
    "Show total sales by region",
    "Which sales rep generated the most revenue in 2025?",
    "Show monthly revenue trends",
    "What are the top 10 customers by revenue?",
]


@st.cache_data(ttl=30, show_spinner=False)
def landing_stats() -> dict:
    stats = db.get_dashboard_stats()
    return {
        "tables": stats["table_count"],
        "records": stats["total_records"],
        "relationships": len(db.list_relationships()),
        "queries": stats["query_count"],
    }


def ask(question: str) -> None:
    st.session_state.ask_again = question
    st.switch_page("app_pages/ask_ai.py")


st.html(
    """
    <style>
      .elva-hero { text-align: center; padding: 3.5rem 1rem 1.5rem; }
      .elva-pill { display: inline-block; padding: .3rem .9rem; border-radius: 999px; font-size: .8rem;
                   font-weight: 600; color: #2563EB; background: #EFF6FF; border: 1px solid #BFDBFE; }
      .elva-hero h1 { font-size: clamp(2.4rem, 5vw, 3.8rem); line-height: 1.08; font-weight: 700;
                      letter-spacing: -.03em; color: #0F172A; margin: 1.2rem auto .9rem; max-width: 820px; }
      .elva-grad { background: linear-gradient(90deg, #2563EB, #7C3AED); -webkit-background-clip: text;
                   background-clip: text; color: transparent; }
      .elva-hero p { font-size: 1.1rem; color: #475569; max-width: 640px; margin: 0 auto; line-height: 1.6; }
    </style>
    <div class="elva-hero">
      <span class="elva-pill">AI data analyst for PostgreSQL</span>
      <h1>Ask your data anything.<br><span class="elva-grad">Get answers in seconds.</span></h1>
      <p>ELVA turns plain-English questions into safe, validated SQL, runs it on your database and
         explains the result with tables and charts. No SQL knowledge needed.</p>
    </div>
    """
)

_, buttons, _ = st.columns([1, 2, 1])
with buttons:
    with st.container(horizontal=True, horizontal_alignment="center"):
        if st.button("Start asking", type="primary", icon=":material/auto_awesome:"):
            st.switch_page("app_pages/ask_ai.py")
        if st.button("Upload your data", icon=":material/upload_file:"):
            st.switch_page("app_pages/upload_dataset.py")

st.space("medium")

stats = landing_stats()
metrics = [("Tables", stats["tables"]), ("Records", stats["records"]),
           ("Relationships detected", stats["relationships"]), ("Questions answered", stats["queries"])]
for column, (label, value) in zip(st.columns(4), metrics):
    column.metric(label, f"{value:,}", border=True)

st.space("medium")
st.subheader("Try a question")
example_columns = st.columns(2)
for i, question in enumerate(EXAMPLES):
    if example_columns[i % 2].button(question, key=f"example_{i}", icon=":material/arrow_outward:", width="stretch"):
        ask(question)

st.space("medium")
st.subheader("How it works")
steps = [
    (":material/upload_file:", "1. Connect your data",
     "Upload CSV or Excel files. ELVA detects column types and links related tables automatically."),
    (":material/chat:", "2. Ask in plain English",
     "The AI reads your real schema and relationships, then writes the SQL, including multi-table joins."),
    (":material/insights:", "3. Get answers",
     "Safe, read-only execution with an interactive table, a recommended chart and a plain-English explanation."),
]
for column, (icon, title, body) in zip(st.columns(3), steps):
    with column.container(border=True, height="stretch"):
        st.markdown(f"#### {icon} {title}")
        st.caption(body)

st.space("medium")
st.subheader("Built for trust")
features = [
    (":material/schema:", "Schema-aware",
     "Only relevant tables, columns and join paths are sent to the model. Never your raw records."),
    (":material/verified_user:", "Safe by design",
     "SELECT-only validation, a read-only database role, timeouts and row limits on every query."),
    (":material/autorenew:", "Self-correcting",
     "If a query fails validation or execution, the error goes back to the AI to fix automatically."),
    (":material/hub:", "Multi-table joins",
     "Relationships between datasets are detected and confirmed by matching values."),
    (":material/bar_chart:", "Instant charts",
     "Bar, line, pie, scatter and KPI views chosen for the shape of your result. Export to CSV or Excel."),
    (":material/history:", "Full history",
     "Every question and query is logged with status and timing, ready to re-run or explain."),
]
for row in range(0, len(features), 3):
    for column, (icon, title, body) in zip(st.columns(3), features[row:row + 3]):
        with column.container(border=True, height="stretch"):
            st.markdown(f"**{icon} {title}**")
            st.caption(body)

st.space("large")
st.divider()
st.caption("ELVA · Streamlit · PostgreSQL · OpenAI-compatible LLMs · sqlglot · Plotly")
