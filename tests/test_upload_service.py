"""CSV / Excel upload tests: parsing, cleaning, type inference and table creation."""

import io
from datetime import date
from decimal import Decimal

import pandas as pd
import pytest
from sqlalchemy import text

from services.upload_service import (
    UploadError,
    clean_dataframe,
    create_table,
    infer_column_specs,
    infer_sql_type,
    list_excel_sheets,
    read_file,
    suggest_primary_key,
    suggest_table_name,
)
from utils.validators import ValidationError, deduplicate_names, sanitize_identifier


# ------------------------------------------------------------------ reading
def test_reads_csv_with_semicolon_delimiter_and_bom():
    content = "\ufeffid;name;amount\n1;Alice;10.5\n2;Bob;20\n".encode("utf-8")
    df = read_file(content, "data.csv")
    assert list(df.columns) == ["id", "name", "amount"]
    assert len(df) == 2


def test_reads_latin1_csv():
    content = "city,count\nSão Paulo,3\nMünchen,4\n".encode("latin-1")
    df = read_file(content, "cities.csv")
    assert df.iloc[1]["city"] == "München"


def test_reads_excel_and_lists_sheets():
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        pd.DataFrame({"a": [1, 2]}).to_excel(writer, sheet_name="first", index=False)
        pd.DataFrame({"b": ["x", "y", "z"]}).to_excel(writer, sheet_name="second", index=False)
    content = buffer.getvalue()
    assert list_excel_sheets(content, "book.xlsx") == ["first", "second"]
    assert len(read_file(content, "book.xlsx", sheet_name="second")) == 3


@pytest.mark.parametrize("filename", ["data.txt", "image.png", "noextension"])
def test_rejects_unsupported_file_types(filename):
    with pytest.raises(ValidationError, match="Unsupported file type"):
        read_file(b"a,b\n1,2\n", filename)


def test_rejects_empty_file():
    with pytest.raises(UploadError, match="empty"):
        read_file(b"", "empty.csv")


def test_rejects_header_only_file():
    with pytest.raises(UploadError, match="no data rows"):
        read_file(b"a,b,c\n", "header.csv")


def test_rejects_malformed_csv():
    with pytest.raises(UploadError, match="malformed"):
        read_file(b"a,b\n1,2\n3,4,5,6\n", "bad.csv")


def test_rejects_corrupt_excel():
    with pytest.raises(UploadError):
        read_file(b"this is not a workbook", "broken.xlsx")


# ----------------------------------------------------------------- cleaning
def test_cleans_duplicate_missing_and_unsafe_column_names():
    raw = pd.DataFrame([[1, 2, 3, 4, 5]], columns=["Order ID", "order id", "", "Unnamed: 3", "Total ($)"])
    df, originals, _ = clean_dataframe(raw)
    assert list(df.columns) == ["order_id", "order_id_2", "column_3", "column_4", "total"]
    assert originals["order_id_2"] == "order id"


def test_drops_empty_rows_and_optional_duplicates():
    raw = pd.DataFrame({"a": ["1", None, "1", "2"], "b": ["x", None, "x", "y"]})
    df, _, stats = clean_dataframe(raw, drop_duplicate_rows=True)
    assert len(df) == 2
    assert stats["empty_rows_removed"] == 1 and stats["duplicate_rows_removed"] == 1


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("Customer Name", "customer_name"), ("orderDate", "order_date"), ("2024 Sales", "column_2024_sales"),
     ("select", "select_"), ("  ", "column_"), ("Prix (€)", "prix")],
)
def test_sanitize_identifier(raw, expected):
    assert sanitize_identifier(raw) == expected


def test_deduplicate_names():
    assert deduplicate_names(["a", "a", "a", "b"]) == ["a", "a_2", "a_3", "b"]


# ----------------------------------------------------------- type inference
@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (["1", "2", "3"], "INTEGER"),
        (["1", "99999999999"], "BIGINT"),
        (["1.5", "2", "-3.25"], "NUMERIC"),
        (["1,234.50", "2,000.00"], "NUMERIC"),
        (["true", "false", "TRUE"], "BOOLEAN"),
        (["yes", "no"], "BOOLEAN"),
        (["0", "1", "1"], "INTEGER"),
        (["2024-01-05", "2024-12-31"], "DATE"),
        (["2024-01-05 10:30:00", "2024-01-06 00:00:00"], "TIMESTAMP"),
        (["00123", "00456"], "TEXT"),
        (["North", "South"], "TEXT"),
        ([None, None], "TEXT"),
        (["1", None, "3"], "INTEGER"),
    ],
)
def test_infer_sql_type(values, expected):
    assert infer_sql_type(pd.Series(values, dtype=object)) == expected


def test_suggest_primary_key_and_table_name():
    df = pd.DataFrame({"customer_id": ["1", "2", "3"], "name": ["a", "b", "c"]})
    specs = infer_column_specs(df)
    assert suggest_primary_key(df, specs, "customers") == "customer_id"
    assert suggest_table_name("Sales Report 2024.xlsx") == "sales_report_2024"


# ----------------------------------------------------------- table creation
CSV = b"""Order ID,Customer,Order Date,Amount,Paid,Notes
1,Alice,2024-01-05,10.50,yes,
2,Bob,2024-02-10,20,no,first order
3,Alice,2024-02-11,not-a-number,yes,
"""


def test_create_table_from_csv_inserts_typed_rows(db):
    df, originals, _ = clean_dataframe(read_file(CSV, "orders.csv"))
    specs = infer_column_specs(df, originals)
    types = {s.name: s.sql_type for s in specs}
    assert types == {"order_id": "INTEGER", "customer": "TEXT", "order_date": "DATE", "amount": "TEXT",
                     "paid": "BOOLEAN", "notes": "TEXT"}

    # The user switches "amount" to NUMERIC in the UI; the bad cell becomes NULL with a warning.
    for spec in specs:
        if spec.name == "amount":
            spec.sql_type = "NUMERIC"
    result = create_table(db, "orders", df, specs, primary_key="order_id", original_filename="orders.csv")
    assert result.rows_inserted == 3
    assert result.coercion_warnings and "amount" in result.coercion_warnings[0]

    with db.engine.connect() as conn:
        rows = conn.execute(text(f"SELECT order_id, order_date, amount, paid, notes FROM {db.qualified('orders')} "
                                 "ORDER BY order_id")).all()
    assert rows[0] == (1, date(2024, 1, 5), Decimal("10.50"), True, None)
    assert rows[2][2] is None
    assert [c.name for c in db.get_columns("orders") if c.is_primary_key] == ["order_id"]

    registry = db.list_datasets()
    assert registry.iloc[0]["table_name"] == "orders" and registry.iloc[0]["row_count"] == 3


def test_create_table_conflict_replace_and_append(db):
    df, originals, _ = clean_dataframe(read_file(b"id,v\n1,a\n2,b\n", "t.csv"))
    specs = infer_column_specs(df, originals)
    create_table(db, "things", df, specs)
    with pytest.raises(UploadError, match="already exists"):
        create_table(db, "things", df, specs)
    create_table(db, "things", df, specs, if_exists="append")
    assert next(t.row_count for t in db.list_tables() if t.name == "things") == 4
    create_table(db, "things", df, specs, if_exists="replace")
    assert next(t.row_count for t in db.list_tables() if t.name == "things") == 2


def test_create_table_rejects_bad_names_and_duplicate_keys(db):
    df, originals, _ = clean_dataframe(read_file(b"id,v\n1,a\n1,b\n", "t.csv"))
    specs = infer_column_specs(df, originals)
    with pytest.raises(ValidationError):
        create_table(db, "Bad Name; DROP TABLE x", df, specs)
    with pytest.raises(ValidationError):
        create_table(db, "select", df, specs)
    with pytest.raises(UploadError, match="duplicate values"):
        create_table(db, "dupes", df, specs, primary_key="id")
    assert not db.table_exists("dupes")
