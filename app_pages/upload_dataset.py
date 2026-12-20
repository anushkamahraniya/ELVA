import hashlib

import pandas as pd
import streamlit as st

from services.schema_service import SchemaService
from services.upload_service import (
    SUPPORTED_TYPES,
    ColumnSpec,
    UploadError,
    ValidationError,
    clean_dataframe,
    create_table,
    infer_column_specs,
    list_excel_sheets,
    read_file,
    suggest_primary_key,
    suggest_table_name,
)
from ui.components import get_db, get_settings, refresh_data_caches
from utils.validators import sanitize_identifier

db = get_db()
settings = get_settings()

st.caption("Upload CSV or Excel files. Columns and data types are detected automatically; review them, "
           "then create a PostgreSQL table. Related tables are linked automatically for multi-table questions.")

files = st.file_uploader(
    "Upload datasets", type=["csv", "xlsx", "xls"], accept_multiple_files=True,
    help=f"Up to {settings.max_upload_mb} MB per file. You can upload several files and import each one.",
)

if not files:
    st.info("Drop one or more files above to begin. Tip: upload related files (e.g. customers.csv and "
            "orders.csv) to ask questions that join them.", icon=":material/upload_file:")
    st.stop()


@st.cache_data(show_spinner=False, max_entries=20)
def parse_upload(content: bytes, filename: str, sheet: str | None, drop_duplicates: bool):
    raw = read_file(content, filename, sheet_name=sheet)
    df, originals, stats = clean_dataframe(raw, drop_duplicate_rows=drop_duplicates)
    specs = infer_column_specs(df, originals)
    return df, originals, stats, [s.__dict__ for s in specs], raw.shape


existing_tables = set(db.table_names())

for file in files:
    content = file.getvalue()
    file_key = hashlib.md5(content).hexdigest()[:10]
    with st.container(border=True):
        st.subheader(file.name, anchor=False)
        if len(content) > settings.max_upload_mb * 1024 * 1024:
            st.error(f"File is larger than the {settings.max_upload_mb} MB limit.", icon=":material/error:")
            continue

        try:
            sheets = list_excel_sheets(content, file.name)
            options_cols = st.columns([2, 2, 1.5, 1.5])
            sheet = None
            if sheets:
                sheet = options_cols[0].selectbox("Sheet", sheets, key=f"sheet_{file_key}")
            drop_duplicates = options_cols[2].toggle("Drop duplicate rows", key=f"dedupe_{file_key}")
            df, originals, stats, spec_dicts, raw_shape = parse_upload(content, file.name, sheet, drop_duplicates)
        except (UploadError, ValidationError) as error:
            st.error(str(error), icon=":material/error:")
            continue

        default_name = suggest_table_name(file.name if not sheet or len(sheets) == 1 else f"{file.name}_{sheet}")
        table_name = options_cols[1].text_input("Table name", value=default_name, key=f"name_{file_key}",
                                                max_chars=63, help="Lowercase letters, digits and underscores.")
        if_exists_label = options_cols[3].selectbox(
            "If table exists", ["Fail", "Replace", "Append"], key=f"exists_{file_key}",
            disabled=table_name not in existing_tables,
        )

        notes = []
        renamed = [f"`{orig or '(blank)'}` → `{new}`" for new, orig in originals.items() if orig != new]
        if renamed:
            notes.append(f"Renamed {len(renamed)} column(s) to safe SQL names: " + ", ".join(renamed[:6])
                         + (" …" if len(renamed) > 6 else ""))
        if stats["empty_rows_removed"]:
            notes.append(f"Removed {stats['empty_rows_removed']} empty row(s).")
        if stats["empty_columns_removed"]:
            notes.append(f"Removed {stats['empty_columns_removed']} empty unnamed column(s).")
        if stats["duplicate_rows_removed"]:
            notes.append(f"Removed {stats['duplicate_rows_removed']} duplicate row(s).")
        missing = int(df.isna().sum().sum())
        if missing:
            notes.append(f"{missing:,} missing value(s) will be stored as NULL.")
        st.caption(f"{len(df):,} rows × {len(df.columns)} columns" + ("  \n" + "  \n".join(notes) if notes else ""))

        preview_tab, columns_tab = st.tabs([":material/table: Preview", ":material/view_column: Columns and types"])
        with preview_tab:
            st.dataframe(df.head(100), hide_index=True, height=300)
        with columns_tab:
            specs_df = pd.DataFrame(spec_dicts).rename(columns={"name": "column_name", "sql_type": "data_type"})
            edited = st.data_editor(
                specs_df[["original_name", "column_name", "data_type", "null_count"]],
                hide_index=True, key=f"specs_{file_key}", num_rows="fixed",
                column_config={
                    "original_name": st.column_config.TextColumn("Original header", disabled=True),
                    "column_name": st.column_config.TextColumn("Column name", required=True, max_chars=63),
                    "data_type": st.column_config.SelectboxColumn("Data type", options=SUPPORTED_TYPES, required=True),
                    "null_count": st.column_config.NumberColumn("Missing values", disabled=True),
                },
            )

        # Apply column renames from the editor.
        new_names = [str(n).strip() for n in edited["column_name"]]
        specs = [
            ColumnSpec(name=new, original_name=orig, sql_type=dtype, null_count=int(nulls))
            for new, orig, dtype, nulls in zip(new_names, edited["original_name"], edited["data_type"], edited["null_count"])
        ]
        working_df = df.copy()
        working_df.columns = new_names

        pk_default = suggest_primary_key(working_df, specs, table_name)
        pk_options = [None] + new_names
        primary_key = st.selectbox(
            "Primary key (optional)", pk_options, index=pk_options.index(pk_default) if pk_default in pk_options else 0,
            format_func=lambda c: c or "None", key=f"pk_{file_key}",
            help="Must be unique and non-empty. Suggested automatically when an id column is found.",
        )

        problems = []
        for name in new_names:
            if sanitize_identifier(name) != name:
                problems.append(f"`{name}` is not a valid column name (try `{sanitize_identifier(name)}`).")
        if len(set(new_names)) != len(new_names):
            problems.append("Column names must be unique.")
        for problem in problems:
            st.warning(problem, icon=":material/warning:")

        if st.button("Create table", key=f"import_{file_key}", type="primary", icon=":material/database_upload:",
                     disabled=bool(problems)):
            try:
                with st.spinner(f"Creating `{table_name}` and inserting {len(working_df):,} rows…"):
                    result = create_table(
                        db, table_name, working_df, specs, primary_key=primary_key,
                        if_exists=if_exists_label.lower(),
                        source_type="excel" if file.name.lower().endswith((".xlsx", ".xls")) else "csv",
                        display_name=file.name if not sheet else f"{file.name} [{sheet}]",
                        original_filename=file.name,
                    )
                    relationships = SchemaService(db).detect_relationships(persist=True)
            except (UploadError, ValidationError) as error:
                st.error(str(error), icon=":material/error:")
            else:
                refresh_data_caches()
                existing_tables.add(result.table_name)
                st.success(f"Table `{result.table_name}` created with {result.rows_inserted:,} rows.",
                           icon=":material/check_circle:")
                for warning in result.coercion_warnings:
                    st.warning(warning, icon=":material/warning:")
                linked = [r.describe() for r in relationships if result.table_name in (r.from_table, r.to_table)]
                if linked:
                    st.info("Detected relationships: " + ", ".join(f"`{r}`" for r in linked), icon=":material/link:")
                st.toast(f"Imported {result.table_name}", icon=":material/check_circle:")
