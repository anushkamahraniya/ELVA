import pandas as pd
import streamlit as st

from services.schema_service import SchemaService
from services.upload_service import SUPPORTED_TYPES, ColumnSpec, UploadError, ValidationError, create_table
from ui.components import get_db, refresh_data_caches
from utils.validators import sanitize_identifier, validate_table_name

db = get_db()

st.caption("Define a table's columns, add records in the grid, and save it to PostgreSQL.")

DEFAULT_COLUMNS = pd.DataFrame(
    [
        {"column_name": "id", "data_type": "INTEGER", "primary_key": True},
        {"column_name": "name", "data_type": "TEXT", "primary_key": False},
        {"column_name": "created_on", "data_type": "DATE", "primary_key": False},
    ]
)

with st.container(border=True):
    st.markdown("**1. Table and columns**")
    table_name = st.text_input("Table name", placeholder="e.g. suppliers", max_chars=63, key="ct_table_name")
    columns_df = st.data_editor(
        DEFAULT_COLUMNS, num_rows="dynamic", hide_index=True, key="ct_columns",
        column_config={
            "column_name": st.column_config.TextColumn("Column name", required=True, max_chars=63),
            "data_type": st.column_config.SelectboxColumn("Data type", options=SUPPORTED_TYPES, required=True,
                                                         default="TEXT"),
            "primary_key": st.column_config.CheckboxColumn("Primary key", default=False),
        },
    )

columns_df = columns_df.dropna(subset=["column_name"])
columns_df = columns_df[columns_df["column_name"].astype(str).str.strip() != ""]
names = [str(n).strip() for n in columns_df["column_name"]]
types = [t or "TEXT" for t in columns_df["data_type"]]
primary_keys = [n for n, pk in zip(names, columns_df["primary_key"]) if bool(pk)]

problems = []
if table_name:
    try:
        validate_table_name(table_name)
    except ValidationError as error:
        problems.append(str(error))
for name in names:
    if sanitize_identifier(name) != name:
        problems.append(f"`{name}` is not a valid column name (try `{sanitize_identifier(name)}`).")
if len(set(names)) != len(names):
    problems.append("Column names must be unique.")
if len(primary_keys) > 1:
    problems.append("Select at most one primary key column.")
if not names:
    problems.append("Add at least one column.")


def column_config_for(sql_type: str, label: str):
    if sql_type in {"INTEGER", "BIGINT"}:
        return st.column_config.NumberColumn(label, step=1, format="%d")
    if sql_type in {"NUMERIC", "DOUBLE PRECISION"}:
        return st.column_config.NumberColumn(label)
    if sql_type == "BOOLEAN":
        return st.column_config.CheckboxColumn(label, default=False)
    if sql_type == "DATE":
        return st.column_config.DateColumn(label)
    if sql_type == "TIMESTAMP":
        return st.column_config.DatetimeColumn(label)
    return st.column_config.TextColumn(label)


def empty_frame(column_names: list[str], column_types: list[str]) -> pd.DataFrame:
    dtypes = {"INTEGER": "Int64", "BIGINT": "Int64", "NUMERIC": "float64", "DOUBLE PRECISION": "float64",
              "BOOLEAN": "boolean", "DATE": "datetime64[ns]", "TIMESTAMP": "datetime64[ns]", "TEXT": "string"}
    return pd.DataFrame({n: pd.Series(dtype=dtypes.get(t, "string")) for n, t in zip(column_names, column_types)})


with st.container(border=True):
    st.markdown("**2. Records**")
    if problems:
        for problem in problems:
            st.warning(problem, icon=":material/warning:")
        st.stop()
    structure_key = "|".join(f"{n}:{t}" for n, t in zip(names, types))
    records = st.data_editor(
        empty_frame(names, types), num_rows="dynamic", hide_index=True,
        key=f"ct_records_{abs(hash(structure_key))}",
        column_config={n: column_config_for(t, f"{n} ({t.lower()})") for n, t in zip(names, types)},
    )
    st.caption(f"{len(records)} record(s). Use the + row at the bottom of the grid to add records.")

if st.button("Save table", type="primary", icon=":material/save:", disabled=not table_name):
    specs = [ColumnSpec(name=n, original_name=n, sql_type=t, null_count=int(records[n].isna().sum()))
             for n, t in zip(names, types)]
    data = records.astype(object).where(records.notna(), None)
    try:
        result = create_table(db, table_name, data, specs, primary_key=primary_keys[0] if primary_keys else None,
                              if_exists="fail", source_type="manual", display_name=table_name)
        SchemaService(db).detect_relationships(persist=True)
    except (UploadError, ValidationError) as error:
        st.error(str(error), icon=":material/error:")
    else:
        refresh_data_caches()
        st.success(f"Table `{result.table_name}` created with {result.rows_inserted} record(s).",
                   icon=":material/check_circle:")
        for warning in result.coercion_warnings:
            st.warning(warning, icon=":material/warning:")
