"""AI-Powered Text-to-SQL Analytics Platform - Streamlit entry point.

    streamlit run app.py
"""

import streamlit as st

st.set_page_config(
    page_title="QueryMind · Text-to-SQL Analytics",
    page_icon=":material/query_stats:",
    layout="wide",
)

if "chat" not in st.session_state:
    st.session_state.chat = []  # Ask AI conversation: list of message dicts
if "settings_overrides" not in st.session_state:
    st.session_state.settings_overrides = {}

pages = {
    "": [
        st.Page("app_pages/dashboard.py", title="Dashboard", icon=":material/space_dashboard:", default=True),
    ],
    "Data": [
        st.Page("app_pages/upload_dataset.py", title="Upload dataset", icon=":material/upload_file:"),
        st.Page("app_pages/create_table.py", title="Create table", icon=":material/table_edit:"),
        st.Page("app_pages/database_explorer.py", title="Database explorer", icon=":material/database:"),
    ],
    "Analyze": [
        st.Page("app_pages/ask_ai.py", title="Ask AI", icon=":material/auto_awesome:"),
        st.Page("app_pages/sql_editor.py", title="SQL editor", icon=":material/code:"),
        st.Page("app_pages/query_history.py", title="Query history", icon=":material/history:"),
    ],
    "System": [
        st.Page("app_pages/settings.py", title="Settings", icon=":material/settings:"),
    ],
}

page = st.navigation(pages, position="sidebar")

with st.sidebar:
    st.caption("**QueryMind** · AI data analyst  \nAsk questions in plain English, get SQL, tables and charts.")

st.title(page.title)
page.run()
