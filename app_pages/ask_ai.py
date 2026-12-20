import streamlit as st

from services.llm_service import LLMError
from services.sql_generator import AskResult
from ui.components import get_db, get_engine, render_explanation, render_result, render_sql, status_badge

db = get_db()
engine = get_engine(db)

EXAMPLE_QUESTIONS = [
    "Show total sales by region",
    "What are the top 10 customers by revenue?",
    "Calculate average employee salary by department",
    "Show monthly revenue trends",
    "Which products have the highest sales?",
    "Show customer-wise spending with their number of orders",
]

st.caption("Ask a question about your data in plain English. The AI reads your schema, writes a safe read-only "
           "SQL query, runs it and explains the result. Follow-up questions keep the conversation context.")

chat: list[dict] = st.session_state.chat


def open_in_editor(sql: str) -> None:
    st.session_state.editor_sql_pending = sql
    st.switch_page("app_pages/sql_editor.py")


def follow_up_context() -> list[dict[str, str]]:
    return [
        {"question": m["ask"].question, "sql": m["ask"].sql}
        for m in chat
        if m["role"] == "assistant" and m["ask"].status == "success"
    ]


def render_assistant(message: dict, index: int) -> None:
    ask: AskResult = message["ask"]
    with st.container(horizontal=True, vertical_alignment="center"):
        status_badge(ask.status)
        for table in ask.tables_used or []:
            st.badge(table, icon=":material/table:", color="gray")
        if ask.llm_ms:
            st.caption(f"AI {ask.llm_ms / 1000:.1f}s")

    if ask.status == "unanswerable":
        st.warning(ask.error or "This question can't be answered from the available tables.", icon=":material/help:")
        return
    if ask.explanation:
        st.write(ask.explanation)
    if ask.assumptions:
        st.caption(f"Assumptions: {ask.assumptions}")

    if ask.sql:
        with st.expander("Generated SQL", icon=":material/code:", expanded=ask.status != "success"):
            render_sql(ask.executed_sql or ask.sql)
            with st.container(horizontal=True):
                if st.button("Open in SQL editor", key=f"edit_{index}", icon=":material/edit:"):
                    open_in_editor(ask.sql)
                explain_clicked = st.button("Explain in detail", key=f"explain_{index}",
                                            icon=":material/school:", disabled=engine is None)
            if explain_clicked and engine is not None:
                with st.spinner("Explaining the query…"):
                    try:
                        message["detail"] = engine.explain(ask.sql, ask.question)
                    except LLMError as error:
                        st.error(str(error))
        if len(ask.attempts) > 1:
            with st.expander(f"Self-correction: {len(ask.attempts)} attempts", icon=":material/build:"):
                for number, attempt in enumerate(ask.attempts, start=1):
                    st.markdown(f"**Attempt {number}** · {attempt.stage}")
                    render_sql(attempt.sql)
                    if attempt.error:
                        st.caption(f"Error fed back to the model: {attempt.error}")
        if ask.relevant_tables:
            st.caption("Schema sent to the AI: " + ", ".join(f"`{t}`" for t in ask.relevant_tables))

    if message.get("detail"):
        with st.container(border=True):
            st.markdown("**:material/school: Query explanation**")
            render_explanation(message["detail"])

    if ask.status == "success" and ask.result is not None:
        render_result(ask.result, key=f"result_{index}", chart_hint=ask.chart_type, file_stem=f"query_{index}")
    elif ask.error:
        st.error(ask.error, icon=":material/error:")


# ------------------------------------------------------------------ layout
with st.container(horizontal=True, horizontal_alignment="right"):
    if chat and st.button("New conversation", icon=":material/restart_alt:"):
        st.session_state.chat = []
        st.rerun()

pending = st.session_state.pop("ask_again", None)  # set by Query history → "Ask again"
if not chat and not pending:
    with st.container(border=True):
        st.markdown("**Try an example**")
        choice = st.pills("Example questions", EXAMPLE_QUESTIONS, label_visibility="collapsed", key="example_pick")
        if choice:
            pending = choice

for index, message in enumerate(chat):
    with st.chat_message(message["role"], avatar=":material/person:" if message["role"] == "user" else ":material/auto_awesome:"):
        if message["role"] == "user":
            st.write(message["content"])
        else:
            render_assistant(message, index)

question = st.chat_input("Ask a question about your data…", disabled=engine is None) or pending

if question and engine is not None:
    with st.chat_message("user", avatar=":material/person:"):
        st.write(question)
    with st.chat_message("assistant", avatar=":material/auto_awesome:"):
        with st.status("Thinking…", expanded=False) as status:
            st.write("Reading the schema and selecting relevant tables…")
            result = engine.ask(question, history=follow_up_context())
            status.update(label="Done" if result.status == "success" else "Finished with issues",
                          state="complete" if result.status == "success" else "error")
    chat.append({"role": "user", "content": question})
    chat.append({"role": "assistant", "ask": result})
    if pending:
        st.session_state.pop("example_pick", None)
    st.rerun()
