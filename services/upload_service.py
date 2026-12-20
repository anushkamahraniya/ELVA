"""Turning uploaded files (and manually defined tables) into PostgreSQL tables.

Steps for a file upload:

1. ``read_file``          CSV (encoding + delimiter detection) or Excel -> DataFrame
2. ``clean_dataframe``    sanitise / de-duplicate / fill missing column names,
                          drop fully empty rows and columns, optional de-duplication
3. ``infer_column_specs`` detect PostgreSQL types (INTEGER, NUMERIC, DATE, ...)
4. ``create_table``       build the table with SQLAlchemy (quoted identifiers,
                          optional primary key) and bulk-insert typed values
"""

from __future__ import annotations

import csv
import io
import math
import warnings
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import pandas as pd
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    Integer,
    MetaData,
    Numeric,
    Table,
    Text,
    insert,
)
from sqlalchemy.exc import SQLAlchemyError

from services.database_service import DatabaseService, describe_db_error
from utils.validators import (
    ValidationError,
    deduplicate_names,
    sanitize_identifier,
    validate_table_name,
    validate_upload_filename,
)

SQL_TYPES: dict[str, Any] = {
    "TEXT": Text,
    "INTEGER": Integer,
    "BIGINT": BigInteger,
    "NUMERIC": Numeric,
    "DOUBLE PRECISION": Float,
    "BOOLEAN": Boolean,
    "DATE": Date,
    "TIMESTAMP": DateTime,
}
SUPPORTED_TYPES = list(SQL_TYPES)

TRUE_VALUES = {"true", "t", "yes", "y", "1"}
FALSE_VALUES = {"false", "f", "no", "n", "0"}
INSERT_CHUNK_SIZE = 1000


class UploadError(Exception):
    """User-presentable upload / table-creation failure."""


@dataclass
class ColumnSpec:
    name: str
    original_name: str
    sql_type: str
    null_count: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {"column_name": self.name, "original_name": self.original_name, "data_type": self.sql_type,
                "null_count": self.null_count}


@dataclass
class CreateTableResult:
    table_name: str
    rows_inserted: int
    columns: list[ColumnSpec]
    coercion_warnings: list[str]


# ------------------------------------------------------------------ reading
def list_excel_sheets(content: bytes, filename: str) -> list[str]:
    extension = validate_upload_filename(filename)
    if extension == ".csv":
        return []
    try:
        engine = "xlrd" if extension == ".xls" else "openpyxl"
        return list(pd.ExcelFile(io.BytesIO(content), engine=engine).sheet_names)
    except Exception as error:  # noqa: BLE001
        raise UploadError(f"Could not open the Excel file: {error}") from error


def read_file(content: bytes, filename: str, sheet_name: str | int | None = 0) -> pd.DataFrame:
    """Read CSV/Excel bytes into a DataFrame with every value as raw text/objects."""
    extension = validate_upload_filename(filename)
    if not content:
        raise UploadError("The uploaded file is empty.")

    if extension == ".csv":
        df = _read_csv(content)
    else:
        engine = "xlrd" if extension == ".xls" else "openpyxl"
        try:
            df = pd.read_excel(io.BytesIO(content), sheet_name=sheet_name if sheet_name is not None else 0,
                               engine=engine, dtype=object)
        except ValueError as error:
            raise UploadError(f"Could not read the Excel sheet: {error}") from error
        except Exception as error:  # noqa: BLE001 - xlrd/openpyxl raise many types for corrupt files
            raise UploadError(f"The file is not a valid {extension} workbook: {error}") from error

    if df.shape[1] == 0:
        raise UploadError("No columns were found in the file.")
    if df.dropna(how="all").empty:
        raise UploadError("The file has a header but no data rows.")
    return df


def _read_csv(content: bytes) -> pd.DataFrame:
    text = None
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None or not text.strip():
        raise UploadError("The CSV file is empty or uses an unsupported text encoding.")

    sample = text[:20_000]
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        delimiter = ","
    try:
        df = pd.read_csv(io.StringIO(text), sep=delimiter, dtype=str, keep_default_na=True,
                         skip_blank_lines=True, on_bad_lines="error")
    except pd.errors.EmptyDataError as error:
        raise UploadError("The CSV file has no data.") from error
    except pd.errors.ParserError as error:
        raise UploadError(f"The CSV file is malformed: {str(error).splitlines()[0]}") from error
    return df


# ----------------------------------------------------------------- cleaning
def clean_column_names(columns: list[Any]) -> tuple[list[str], dict[str, str]]:
    """Return safe unique names and a mapping new_name -> original header."""
    cleaned: list[str] = []
    for index, raw in enumerate(columns, start=1):
        raw_text = "" if raw is None or (isinstance(raw, float) and math.isnan(raw)) else str(raw).strip()
        if not raw_text or raw_text.lower().startswith("unnamed:"):
            cleaned.append(f"column_{index}")
        else:
            cleaned.append(sanitize_identifier(raw_text, fallback=f"column_{index}"))
    unique = deduplicate_names(cleaned)
    originals = {new: ("" if raw is None else str(raw)) for new, raw in zip(unique, columns)}
    return unique, originals


def clean_dataframe(df: pd.DataFrame, drop_duplicate_rows: bool = False) -> tuple[pd.DataFrame, dict[str, str], dict[str, int]]:
    """Normalise headers and cells. Returns (df, original header map, cleaning stats)."""
    df = df.copy()
    names, originals = clean_column_names(list(df.columns))
    df.columns = names

    # Strip whitespace in text cells; turn empty strings into missing values.
    for column in df.columns:
        if df[column].dtype == object:
            df[column] = df[column].map(lambda v: v.strip() if isinstance(v, str) else v)
            df[column] = df[column].replace({"": None})

    stats = {"empty_rows_removed": 0, "empty_columns_removed": 0, "duplicate_rows_removed": 0}
    before = len(df)
    df = df.dropna(how="all")
    stats["empty_rows_removed"] = before - len(df)

    empty_columns = [c for c in df.columns if df[c].isna().all() and c.startswith("column_")]
    if empty_columns and len(empty_columns) < len(df.columns):
        df = df.drop(columns=empty_columns)
        stats["empty_columns_removed"] = len(empty_columns)
        originals = {k: v for k, v in originals.items() if k in df.columns}

    if drop_duplicate_rows:
        before = len(df)
        df = df.drop_duplicates()
        stats["duplicate_rows_removed"] = before - len(df)
    return df.reset_index(drop=True), originals, stats


# ---------------------------------------------------------- type inference
def _as_text_series(series: pd.Series) -> pd.Series:
    return series.dropna().map(lambda v: v if isinstance(v, str) else str(v))


def infer_sql_type(series: pd.Series) -> str:
    """Infer the narrowest PostgreSQL type that holds every non-null value."""
    non_null = series.dropna()
    if non_null.empty:
        return "TEXT"

    # Excel cells already carry Python types.
    if all(isinstance(v, bool) for v in non_null):
        return "BOOLEAN"
    if all(isinstance(v, (datetime, pd.Timestamp)) for v in non_null):
        has_time = any((v.hour, v.minute, v.second) != (0, 0, 0) for v in non_null)
        return "TIMESTAMP" if has_time else "DATE"
    if all(isinstance(v, date) and not isinstance(v, datetime) for v in non_null):
        return "DATE"

    values = _as_text_series(non_null)
    lowered = values.str.lower()
    if lowered.isin(TRUE_VALUES | FALSE_VALUES).all() and not values.str.fullmatch(r"[01]").all():
        return "BOOLEAN"

    # Values with leading zeros (zip codes, IDs like "007") must stay text.
    if values.str.fullmatch(r"0\d+").any():
        return "TEXT"

    cleaned_numbers = values.str.replace(",", "", regex=False) if values.str.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?").all() else values
    if cleaned_numbers.str.fullmatch(r"[-+]?\d+").all():
        numbers = pd.to_numeric(cleaned_numbers)
        if numbers.between(-2_147_483_648, 2_147_483_647).all():
            return "INTEGER"
        if numbers.between(-9_223_372_036_854_775_808, 9_223_372_036_854_775_807).all():
            return "BIGINT"
        return "NUMERIC"
    if cleaned_numbers.str.fullmatch(r"[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?").all():
        return "NUMERIC" if not cleaned_numbers.str.contains(r"[eE]").any() else "DOUBLE PRECISION"

    # Dates need a recognisable shape to avoid treating e.g. "1-2" as a date.
    if values.str.contains(r"\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}|\d{4}-\d{2}-\d{2}T").all():
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            parsed = pd.to_datetime(values, errors="coerce", format="mixed")
        if parsed.notna().mean() >= 0.98:
            parsed = parsed.dropna()
            has_time = ((parsed.dt.hour != 0) | (parsed.dt.minute != 0) | (parsed.dt.second != 0)).any()
            return "TIMESTAMP" if has_time else "DATE"
    return "TEXT"


def infer_column_specs(df: pd.DataFrame, originals: dict[str, str] | None = None) -> list[ColumnSpec]:
    originals = originals or {}
    return [
        ColumnSpec(name=column, original_name=originals.get(column, column), sql_type=infer_sql_type(df[column]),
                   null_count=int(df[column].isna().sum()))
        for column in df.columns
    ]


def suggest_primary_key(df: pd.DataFrame, specs: list[ColumnSpec], table_name: str = "") -> str | None:
    """Pick an obvious unique, non-null id column (``id``, ``<table>_id``) if there is one."""
    singular = table_name[:-1] if table_name.endswith("s") else table_name
    preferred = ["id", f"{table_name}_id", f"{singular}_id"]
    candidates = [c.name for c in specs if c.sql_type in {"INTEGER", "BIGINT", "TEXT"}]
    ordered = [c for c in preferred if c in candidates] + [c for c in candidates if c.endswith("_id")][:1]
    for column in ordered:
        series = df[column]
        if series.notna().all() and series.is_unique:
            return column
    return None


# ---------------------------------------------------------------- coercion
def _coerce_value(value: Any, sql_type: str) -> Any:
    if value is None or (isinstance(value, float) and math.isnan(value)) or value is pd.NaT:
        return None
    if isinstance(value, str):
        value = value.strip()
        if value == "":
            return None
    if sql_type == "TEXT":
        if isinstance(value, (datetime, pd.Timestamp)):
            return value.isoformat()
        return str(value)
    if sql_type in {"INTEGER", "BIGINT"}:
        if isinstance(value, bool):
            return int(value)
        number = Decimal(str(value).replace(",", ""))
        if number != number.to_integral_value():
            raise ValueError(f"{value!r} is not a whole number")
        return int(number)
    if sql_type == "NUMERIC":
        return Decimal(str(value).replace(",", ""))
    if sql_type == "DOUBLE PRECISION":
        return float(str(value).replace(",", ""))
    if sql_type == "BOOLEAN":
        if isinstance(value, bool):
            return value
        text = str(value).lower()
        if text in TRUE_VALUES:
            return True
        if text in FALSE_VALUES:
            return False
        raise ValueError(f"{value!r} is not a boolean")
    if sql_type in {"DATE", "TIMESTAMP"}:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            timestamp = pd.to_datetime(value)
        if pd.isna(timestamp):
            return None
        return timestamp.date() if sql_type == "DATE" else timestamp.to_pydatetime()
    raise ValueError(f"Unsupported type {sql_type}")


def coerce_dataframe(df: pd.DataFrame, specs: list[ColumnSpec]) -> tuple[list[dict[str, Any]], list[str]]:
    """Convert every cell to its column's Python type. Unconvertible cells become NULL (reported)."""
    records: list[dict[str, Any]] = []
    failures: dict[str, list[str]] = {}
    columns = [s.name for s in specs]
    types = {s.name: s.sql_type for s in specs}
    for row in df[columns].itertuples(index=False, name=None):
        record = {}
        for column, value in zip(columns, row):
            try:
                record[column] = _coerce_value(value, types[column])
            except (ValueError, TypeError, InvalidOperation, OverflowError, pd.errors.ParserError):
                record[column] = None
                failures.setdefault(column, []).append(str(value))
        records.append(record)
    warnings_list = [
        f"{len(bad)} value(s) in '{column}' could not be converted to {types[column]} and were stored as NULL "
        f"(e.g. {', '.join(repr(v) for v in bad[:3])})."
        for column, bad in failures.items()
    ]
    return records, warnings_list


# ---------------------------------------------------------------- creation
def create_table(
    db: DatabaseService,
    table_name: str,
    df: pd.DataFrame,
    specs: list[ColumnSpec],
    *,
    primary_key: str | None = None,
    if_exists: str = "fail",  # fail | replace | append
    source_type: str = "csv",
    display_name: str | None = None,
    original_filename: str | None = None,
    description: str | None = None,
) -> CreateTableResult:
    """Create (or replace/append to) a table in the data schema and insert the rows."""
    table_name = validate_table_name(table_name)
    if not specs:
        raise UploadError("A table needs at least one column.")
    names = [s.name for s in specs]
    if len(set(names)) != len(names):
        raise UploadError("Column names must be unique.")
    for spec in specs:
        if spec.sql_type not in SQL_TYPES:
            raise UploadError(f"Unsupported data type '{spec.sql_type}' for column '{spec.name}'.")
        validate_column = sanitize_identifier(spec.name)
        if validate_column != spec.name:
            raise UploadError(f"Invalid column name '{spec.name}'. Suggested: '{validate_column}'.")
    if primary_key and primary_key not in names:
        raise UploadError(f"Primary key column '{primary_key}' is not one of the table columns.")

    records, coercion_warnings = coerce_dataframe(df, specs) if not df.empty else ([], [])
    if primary_key:
        keys = [r[primary_key] for r in records]
        if any(k is None for k in keys):
            raise UploadError(f"Primary key '{primary_key}' contains empty values.")
        if len(set(keys)) != len(keys):
            raise UploadError(f"Primary key '{primary_key}' contains duplicate values.")

    exists = db.table_exists(table_name)
    if exists and if_exists == "fail":
        raise UploadError(f"A table named '{table_name}' already exists. Choose another name, replace or append.")

    table = Table(
        table_name,
        MetaData(schema=db.data_schema),
        *[Column(s.name, SQL_TYPES[s.sql_type](), primary_key=(s.name == primary_key), nullable=(s.name != primary_key))
          for s in specs],
    )
    try:
        with db.engine.begin() as conn:
            if exists and if_exists == "replace":
                table.drop(conn)
            if not exists or if_exists == "replace":
                table.create(conn)
            for start in range(0, len(records), INSERT_CHUNK_SIZE):
                conn.execute(insert(table), records[start : start + INSERT_CHUNK_SIZE])
    except SQLAlchemyError as error:
        message, _ = describe_db_error(error)
        raise UploadError(f"PostgreSQL rejected the data: {message}") from error

    total_rows = len(records)
    if exists and if_exists == "append":
        total_rows = next((t.row_count for t in db.list_tables() if t.name == table_name), total_rows)
    column_meta = [dict(s.as_dict(), is_primary_key=(s.name == primary_key)) for s in specs]
    db.register_dataset(table_name, display_name or table_name, source_type, column_meta, total_rows,
                        original_filename=original_filename, description=description)
    return CreateTableResult(table_name, len(records), specs, coercion_warnings)


def suggest_table_name(filename: str) -> str:
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    return sanitize_identifier(stem, fallback="dataset")


__all__ = [
    "ColumnSpec", "CreateTableResult", "UploadError", "ValidationError", "SUPPORTED_TYPES", "clean_dataframe",
    "create_table", "infer_column_specs", "list_excel_sheets", "read_file", "suggest_primary_key",
    "suggest_table_name",
]
