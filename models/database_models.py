"""Application metadata tables.

Business datasets live in the ``DATA_SCHEMA`` schema; everything the app needs
to run (dataset registry, column metadata, detected relationships and query
history) lives in ``META_SCHEMA``. Keeping them apart means the read-only role
used for AI queries can be granted the data schema only.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)

from config import load_settings

META_SCHEMA = load_settings().meta_schema

metadata = MetaData(schema=META_SCHEMA)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


datasets = Table(
    "datasets",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("table_name", String(63), nullable=False, unique=True),
    Column("display_name", String(255), nullable=False),
    Column("source_type", String(20), nullable=False),  # csv | excel | manual
    Column("original_filename", String(255)),
    Column("description", Text),
    Column("row_count", Integer, nullable=False, default=0),
    Column("column_count", Integer, nullable=False, default=0),
    Column("created_at", DateTime(timezone=True), nullable=False, default=utcnow),
    Column("updated_at", DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow),
)

dataset_columns = Table(
    "dataset_columns",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("dataset_id", Integer, ForeignKey(f"{META_SCHEMA}.datasets.id", ondelete="CASCADE"), nullable=False),
    Column("position", Integer, nullable=False),
    Column("column_name", String(63), nullable=False),
    Column("original_name", String(255)),
    Column("data_type", String(40), nullable=False),
    Column("is_primary_key", Boolean, nullable=False, default=False),
    Column("null_count", Integer, nullable=False, default=0),
    UniqueConstraint("dataset_id", "column_name", name="uq_dataset_column"),
)

table_relationships = Table(
    "table_relationships",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("from_table", String(63), nullable=False),
    Column("from_column", String(63), nullable=False),
    Column("to_table", String(63), nullable=False),
    Column("to_column", String(63), nullable=False),
    Column("source", String(20), nullable=False),  # declared | inferred | manual
    Column("confidence", Float, nullable=False, default=1.0),
    Column("created_at", DateTime(timezone=True), nullable=False, default=utcnow),
    UniqueConstraint("from_table", "from_column", "to_table", "to_column", name="uq_relationship"),
)

query_history = Table(
    "query_history",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("question", Text),  # NULL for SQL typed in the editor
    Column("generated_sql", Text),
    Column("executed_sql", Text),
    Column("source", String(20), nullable=False),  # ai | editor
    Column("status", String(20), nullable=False),  # success | error | rejected | timeout
    Column("error_message", Text),
    Column("row_count", Integer),
    Column("duration_ms", Float),
    Column("model", String(100)),
    Column("explanation", Text),
    Column("created_at", DateTime(timezone=True), nullable=False, default=utcnow),
)
