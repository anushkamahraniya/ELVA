import pandas as pd
import streamlit as st

from services.database_service import QueryExecutionError
from services.schema_service import SchemaService
from ui.components import get_db, refresh_data_caches

db = get_db()
schema_service = SchemaService(db)


@st.cache_data(ttl=30, show_spinner=False)
def load_tables() -> pd.DataFrame:
    return pd.DataFrame([t.__dict__ for t in db.list_tables()], columns=["name", "row_count", "column_count"])


@st.cache_data(ttl=30, show_spinner=False)
def load_datasets() -> pd.DataFrame:
    return db.list_datasets()


tables = load_tables()
if tables.empty:
    st.info("No tables yet. Upload a dataset or create a table first.", icon=":material/info:")
    st.page_link("app_pages/upload_dataset.py", label="Upload a dataset", icon=":material/upload_file:")
    st.stop()

datasets = load_datasets()
sources = dict(zip(datasets["table_name"], datasets["source_type"])) if not datasets.empty else {}
tables["source"] = tables["name"].map(lambda n: sources.get(n, "external"))

st.caption(f"Schema `{db.data_schema}` · {len(tables)} tables · {int(tables['row_count'].sum()):,} records")

overview, relationships_tab = st.tabs([":material/table_view: Tables", ":material/link: Relationships"])

with overview:
    event = st.dataframe(
        tables, hide_index=True, on_select="rerun", selection_mode="single-row", key="explorer_tables",
        column_config={
            "name": st.column_config.TextColumn("Table"),
            "row_count": st.column_config.NumberColumn("Records", format="localized"),
            "column_count": st.column_config.NumberColumn("Columns"),
            "source": st.column_config.TextColumn("Source"),
        },
    )
    selected_rows = event.selection.rows
    default_table = tables.iloc[selected_rows[0]]["name"] if selected_rows else tables.iloc[0]["name"]
    table_list = list(tables["name"])
    table = st.selectbox("Inspect table", table_list, index=table_list.index(default_table))

    columns = db.get_columns(table)
    meta_columns = db.get_dataset_columns(table)
    original_names = dict(zip(meta_columns["column_name"], meta_columns["original_name"])) if not meta_columns.empty else {}
    info = tables[tables["name"] == table].iloc[0]

    with st.container(horizontal=True):
        st.metric("Records", f"{int(info['row_count']):,}", border=True)
        st.metric("Columns", int(info["column_count"]), border=True)
        st.metric("Primary key", ", ".join(c.name for c in columns if c.is_primary_key) or "-", border=True)

    schema_col, preview_col = st.columns([1, 2])
    with schema_col:
        with st.container(border=True):
            st.markdown("**Schema**")
            schema_df = pd.DataFrame([
                {"column": c.name, "type": c.data_type, "nullable": c.nullable, "pk": c.is_primary_key,
                 "original header": original_names.get(c.name) or ""}
                for c in columns
            ])
            st.dataframe(schema_df, hide_index=True, column_config={
                "pk": st.column_config.CheckboxColumn("PK"),
                "nullable": st.column_config.CheckboxColumn("Nullable"),
            })
    with preview_col:
        with st.container(border=True):
            limit = st.segmented_control("Preview rows", [10, 50, 100, 500], default=50, required=True)
            try:
                st.dataframe(db.preview_table(table, limit), hide_index=True, height=350)
            except QueryExecutionError as error:
                st.error(str(error))

    @st.dialog("Drop table")
    def confirm_drop(name: str) -> None:
        st.write(f"This permanently deletes `{name}` and all of its records.")
        confirmation = st.text_input("Type the table name to confirm")
        if st.button("Drop table", type="primary", disabled=confirmation != name, icon=":material/delete:"):
            db.drop_table(name)
            refresh_data_caches()
            st.rerun()

    with st.expander("Danger zone", icon=":material/warning:"):
        if st.button(f"Drop `{table}`", icon=":material/delete:"):
            confirm_drop(table)

with relationships_tab:
    st.caption("Relationships tell the AI how to JOIN tables. They are detected automatically from column names "
               "and confirmed by checking that values match. You can also add them manually.")
    relationships = db.list_relationships()
    declared = db.get_declared_foreign_keys()
    rows = [{"id": None, "from": f"{a}.{b}", "to": f"{c}.{d}", "source": "declared", "confidence": 1.0}
            for a, b, c, d in declared]
    rows += [{"id": r["id"], "from": f"{r['from_table']}.{r['from_column']}", "to": f"{r['to_table']}.{r['to_column']}",
              "source": r["source"], "confidence": r["confidence"]} for r in relationships]

    if rows:
        rel_df = pd.DataFrame(rows)
        rel_event = st.dataframe(
            rel_df.drop(columns=["id"]), hide_index=True, on_select="rerun", selection_mode="single-row",
            key="relationships_table",
            column_config={"confidence": st.column_config.ProgressColumn("Value match", min_value=0, max_value=1,
                                                                         format="percent")},
        )
        if rel_event.selection.rows:
            chosen = rel_df.iloc[rel_event.selection.rows[0]]
            if chosen["id"] is not None and st.button(f"Remove {chosen['from']} → {chosen['to']}",
                                                       icon=":material/link_off:"):
                db.delete_relationship(int(chosen["id"]))
                st.rerun()
    else:
        st.info("No relationships found yet.", icon=":material/info:")

    with st.container(horizontal=True):
        if st.button("Re-detect relationships", icon=":material/refresh:"):
            with st.spinner("Checking column names and matching values…"):
                found = schema_service.detect_relationships(persist=True)
            st.toast(f"{len(found)} relationship(s) detected", icon=":material/link:")
            st.rerun()

    with st.container(border=True):
        st.markdown("**Add a relationship manually**")
        all_columns = db.get_all_columns()
        c1, c2, c3, c4 = st.columns(4)
        from_table = c1.selectbox("From table", table_list, key="rel_from_table")
        from_column = c2.selectbox("From column", [c.name for c in all_columns.get(from_table, [])], key="rel_from_col")
        to_table = c3.selectbox("To table", table_list, key="rel_to_table")
        to_column = c4.selectbox("To column", [c.name for c in all_columns.get(to_table, [])], key="rel_to_col")
        if st.button("Add relationship", icon=":material/add_link:"):
            if from_table == to_table and from_column == to_column:
                st.error("Choose two different columns.")
            else:
                total, matched = db.value_overlap(from_table, from_column, to_table, to_column)
                confidence = matched / total if total else 0.0
                db.save_relationships([{"from_table": from_table, "from_column": from_column, "to_table": to_table,
                                        "to_column": to_column, "confidence": confidence}], source="manual")
                st.toast(f"Added {from_table}.{from_column} → {to_table}.{to_column} "
                         f"({confidence:.0%} of values match)", icon=":material/add_link:")
                st.rerun()
