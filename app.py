"""ELVA: AI-powered Text-to-SQL analytics platform (Streamlit entry point)."""

import streamlit as st

st.set_page_config(
    page_title="ELVA · AI Data Analyst",
    page_icon="assets/icon.svg",
    layout="wide",
)

if "chat" not in st.session_state:
    st.session_state.chat = []  # Ask AI conversation: list of message dicts
if "settings_overrides" not in st.session_state:
    st.session_state.settings_overrides = {}

st.logo("assets/logo.svg", icon_image="assets/icon.svg", size="large")

pages = {
    "": [
        st.Page("app_pages/home.py", title="Home", icon=":material/home:", default=True),
    ],
    "Analyze": [
        st.Page("app_pages/ask_ai.py", title="Ask AI", icon=":material/auto_awesome:"),
        st.Page("app_pages/sql_editor.py", title="SQL editor", icon=":material/code:"),
        st.Page("app_pages/query_history.py", title="Query history", icon=":material/history:"),
    ],
    "Data": [
        st.Page("app_pages/upload_dataset.py", title="Upload dataset", icon=":material/upload_file:"),
        st.Page("app_pages/create_table.py", title="Create table", icon=":material/table_edit:"),
        st.Page("app_pages/database_explorer.py", title="Database explorer", icon=":material/database:"),
    ],
    "System": [
        st.Page("app_pages/settings.py", title="Settings", icon=":material/settings:"),
        st.Page("app_pages/dashboard.py", title="Dashboard", icon=":material/space_dashboard:"),
    ],
}

page = st.navigation(pages, position="sidebar")


if page.title != "Home":
    st.title(page.title)
page.run()
