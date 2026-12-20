"""PostgreSQL access layer.

Two engines are used:

* the **admin engine** (``DATABASE_URL``) creates tables, inserts uploaded
  data and stores application metadata;
* the **read-only engine** (``READONLY_DATABASE_URL``) runs every user/AI query.
  It should log in as a role that only has ``SELECT`` on the data schema (see
  ``scripts/init_db.py``). If it is not configured the admin engine is used,
  but queries still run inside ``READ ONLY`` transactions with a statement
  timeout, and the SQL validator still applies.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Iterable

import pandas as pd
from sqlalchemy import Engine, create_engine, delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from config import Settings, normalize_database_url
from models.database_models import (
    dataset_columns,
    datasets,
    metadata,
    query_history,
    table_relationships,
)
from utils.helpers import timer

POSTGRES_TIMEOUT_CODE = "57014"


class DatabaseError(Exception):
    """Base class for database-layer errors with user-friendly messages."""


class DatabaseNotConfiguredError(DatabaseError):
    pass


class DatabaseConnectionError(DatabaseError):
    pass


class QueryTimeoutError(DatabaseError):
    pass


class QueryExecutionError(DatabaseError):
    pass


@dataclass
class QueryResult:
    dataframe: pd.DataFrame
    row_count: int
    truncated: bool
    duration_ms: float
    columns: list[str] = field(default_factory=list)


@dataclass
class TableInfo:
    name: str
    row_count: int
    column_count: int


@dataclass
class ColumnInfo:
    name: str
    data_type: str
    nullable: bool
    is_primary_key: bool = False
    position: int = 0


def describe_db_error(error: BaseException) -> tuple[str, str | None]:
    """Extract PostgreSQL's message and SQLSTATE code from a driver exception."""
    original = getattr(error, "orig", error)
    args = getattr(original, "args", ())
    if args and isinstance(args[0], dict):
        info = args[0]
        message = info.get("M") or str(original)
        if info.get("D"):
            message += f" ({info['D']})"
        if info.get("H"):
            message += f" Hint: {info['H']}"
        return message, info.get("C")
    return str(original).splitlines()[0] if str(original) else type(original).__name__, None


def _make_engine(url: str) -> Engine:
    sqlalchemy_url, connect_args = normalize_database_url(url)
    return create_engine(
        sqlalchemy_url,
        connect_args=connect_args,
        pool_pre_ping=True,
        pool_recycle=300,
        pool_size=5,
        max_overflow=5,
    )


def _coerce_decimal_columns(df: pd.DataFrame) -> pd.DataFrame:
    """pg8000 returns NUMERIC as Decimal; convert to float so charts and maths work."""
    for column in df.columns:
        if df[column].dtype == object:
            non_null = df[column].dropna()
            if not non_null.empty and all(isinstance(v, Decimal) for v in non_null.head(50)):
                df[column] = pd.to_numeric(df[column].map(lambda v: float(v) if v is not None else None))
    return df


class DatabaseService:
    def __init__(self, settings: Settings, engine: Engine | None = None, readonly_engine: Engine | None = None):
        self.settings = settings
        if engine is None:
            if not settings.database_url:
                raise DatabaseNotConfiguredError(
                    "DATABASE_URL is not set. Add it to your .env file or Streamlit secrets."
                )
            engine = _make_engine(settings.database_url)
        self.engine = engine
        if readonly_engine is None and settings.readonly_database_url:
            readonly_engine = _make_engine(settings.readonly_database_url)
        self.readonly_engine = readonly_engine or engine
        self.data_schema = settings.data_schema
        self.meta_schema = settings.meta_schema

    # ------------------------------------------------------------------ setup
    def quote(self, identifier: str) -> str:
        return self.engine.dialect.identifier_preparer.quote(identifier)

    def qualified(self, table_name: str) -> str:
        return f"{self.quote(self.data_schema)}.{self.quote(table_name)}"

    def test_connection(self) -> tuple[bool, str]:
        try:
            with self.engine.connect() as conn:
                version = conn.execute(text("SHOW server_version")).scalar()
            return True, f"PostgreSQL {version}"
        except (SQLAlchemyError, OSError) as error:
            message, _ = describe_db_error(error)
            return False, f"Could not connect to PostgreSQL: {message}"

    def test_readonly_connection(self) -> tuple[bool, str]:
        if self.readonly_engine is self.engine:
            return False, "READONLY_DATABASE_URL not set: queries use the admin connection in READ ONLY transactions."
        try:
            with self.readonly_engine.connect() as conn:
                user = conn.execute(text("SELECT current_user")).scalar()
            return True, f"Connected as read-only role '{user}'"
        except (SQLAlchemyError, OSError) as error:
            message, _ = describe_db_error(error)
            return False, f"Read-only connection failed: {message}"

    def initialize(self) -> None:
        """Create the data and metadata schemas and the metadata tables if missing."""
        try:
            with self.engine.begin() as conn:
                conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {self.quote(self.data_schema)}"))
                conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {self.quote(self.meta_schema)}"))
                metadata.create_all(conn)
        except (SQLAlchemyError, OSError) as error:
            message, _ = describe_db_error(error)
            raise DatabaseConnectionError(f"Could not initialise the database: {message}") from error

    # -------------------------------------------------------- query execution
    def execute_read_only(self, sql: str, max_rows: int, timeout_seconds: int) -> QueryResult:
        """Run a validated SELECT in a read-only transaction with a timeout and a row cap."""
        timeout_ms = int(timeout_seconds * 1000)
        try:
            with self.readonly_engine.connect() as conn:
                transaction = conn.begin()
                try:
                    conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                    conn.exec_driver_sql(f"SET LOCAL statement_timeout = {timeout_ms}")
                    conn.exec_driver_sql(f"SET LOCAL search_path TO {self.quote(self.data_schema)}")
                    with timer() as elapsed:
                        result = conn.exec_driver_sql(sql)
                        columns = list(result.keys())
                        rows = result.fetchmany(max_rows + 1) if result.returns_rows else []
                finally:
                    transaction.rollback()  # read-only: nothing to commit
        except DBAPIError as error:
            message, code = describe_db_error(error)
            if code == POSTGRES_TIMEOUT_CODE:
                raise QueryTimeoutError(
                    f"The query was cancelled after {timeout_seconds}s (statement timeout). "
                    "Try adding filters or aggregating the data."
                ) from error
            raise QueryExecutionError(message) from error
        except (SQLAlchemyError, OSError) as error:
            message, _ = describe_db_error(error)
            raise DatabaseConnectionError(f"Database connection problem: {message}") from error

        truncated = len(rows) > max_rows
        rows = rows[:max_rows]
        df = pd.DataFrame.from_records([tuple(r) for r in rows], columns=columns)
        df = _coerce_decimal_columns(df)
        return QueryResult(df, len(df), truncated, elapsed["ms"], columns)

    # ------------------------------------------------------ schema inspection
    def list_tables(self, with_counts: bool = True) -> list[TableInfo]:
        sql = text(
            """
            SELECT t.table_name, COUNT(c.column_name) AS column_count
            FROM information_schema.tables t
            LEFT JOIN information_schema.columns c
              ON c.table_schema = t.table_schema AND c.table_name = t.table_name
            WHERE t.table_schema = :schema AND t.table_type = 'BASE TABLE'
            GROUP BY t.table_name
            ORDER BY t.table_name
            """
        )
        with self.engine.connect() as conn:
            rows = conn.execute(sql, {"schema": self.data_schema}).all()
            tables = []
            for name, column_count in rows:
                count = 0
                if with_counts:
                    count = conn.execute(text(f"SELECT COUNT(*) FROM {self.qualified(name)}")).scalar() or 0
                tables.append(TableInfo(name, int(count), int(column_count)))
        return tables

    def table_names(self) -> list[str]:
        return [t.name for t in self.list_tables(with_counts=False)]

    def table_exists(self, table_name: str) -> bool:
        sql = text(
            "SELECT 1 FROM information_schema.tables WHERE table_schema = :schema AND table_name = :name"
        )
        with self.engine.connect() as conn:
            return conn.execute(sql, {"schema": self.data_schema, "name": table_name}).first() is not None

    def get_all_columns(self) -> dict[str, list[ColumnInfo]]:
        """Columns of every table in the data schema, in one round trip."""
        sql = text(
            """
            SELECT c.table_name, c.column_name, c.data_type, c.is_nullable = 'YES', c.ordinal_position,
                   EXISTS (
                     SELECT 1 FROM information_schema.table_constraints tc
                     JOIN information_schema.key_column_usage k
                       ON k.constraint_name = tc.constraint_name AND k.table_schema = tc.table_schema
                     WHERE tc.constraint_type = 'PRIMARY KEY' AND tc.table_schema = c.table_schema
                       AND tc.table_name = c.table_name AND k.column_name = c.column_name
                   ) AS is_pk
            FROM information_schema.columns c
            JOIN information_schema.tables t
              ON t.table_schema = c.table_schema AND t.table_name = c.table_name AND t.table_type = 'BASE TABLE'
            WHERE c.table_schema = :schema
            ORDER BY c.table_name, c.ordinal_position
            """
        )
        result: dict[str, list[ColumnInfo]] = {}
        with self.engine.connect() as conn:
            for table, column, dtype, nullable, position, is_pk in conn.execute(sql, {"schema": self.data_schema}):
                result.setdefault(table, []).append(ColumnInfo(column, dtype, bool(nullable), bool(is_pk), int(position)))
        return result

    def get_columns(self, table_name: str) -> list[ColumnInfo]:
        return self.get_all_columns().get(table_name, [])

    def get_declared_foreign_keys(self) -> list[tuple[str, str, str, str]]:
        sql = text(
            """
            SELECT kcu.table_name, kcu.column_name, ccu.table_name, ccu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
            JOIN information_schema.constraint_column_usage ccu
              ON ccu.constraint_name = tc.constraint_name AND ccu.table_schema = tc.table_schema
            WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema = :schema
            """
        )
        with self.engine.connect() as conn:
            return [tuple(r) for r in conn.execute(sql, {"schema": self.data_schema})]

    def preview_table(self, table_name: str, limit: int = 100) -> pd.DataFrame:
        if table_name not in self.table_names():
            raise QueryExecutionError(f"Table '{table_name}' does not exist.")
        limit = max(1, min(int(limit), 10_000))
        with self.engine.connect() as conn:
            result = conn.execute(text(f"SELECT * FROM {self.qualified(table_name)} LIMIT {limit}"))
            df = pd.DataFrame.from_records([tuple(r) for r in result], columns=list(result.keys()))
        return _coerce_decimal_columns(df)

    def distinct_values(self, table_name: str, column_name: str, limit: int) -> list[Any]:
        """Up to ``limit`` distinct non-null values of a column (used for categorical hints)."""
        sql = (
            f"SELECT DISTINCT {self.quote(column_name)} FROM {self.qualified(table_name)} "
            f"WHERE {self.quote(column_name)} IS NOT NULL LIMIT {int(limit)}"
        )
        with self.engine.connect() as conn:
            return [row[0] for row in conn.execute(text(sql))]

    def value_overlap(self, from_table: str, from_column: str, to_table: str, to_column: str) -> tuple[int, int]:
        """(distinct values in from_column, how many of them exist in to_column)."""
        sql = f"""
            SELECT COUNT(DISTINCT a.v), COUNT(DISTINCT b.v)
            FROM (SELECT {self.quote(from_column)}::text AS v FROM {self.qualified(from_table)}
                  WHERE {self.quote(from_column)} IS NOT NULL LIMIT 5000) a
            LEFT JOIN (SELECT DISTINCT {self.quote(to_column)}::text AS v FROM {self.qualified(to_table)}) b
              ON a.v = b.v
        """
        with self.engine.connect() as conn:
            total, matched = conn.execute(text(sql)).one()
        return int(total or 0), int(matched or 0)

    def drop_table(self, table_name: str) -> None:
        if table_name not in self.table_names():
            raise QueryExecutionError(f"Table '{table_name}' does not exist.")
        with self.engine.begin() as conn:
            conn.execute(text(f"DROP TABLE {self.qualified(table_name)}"))
            conn.execute(delete(datasets).where(datasets.c.table_name == table_name))
            conn.execute(
                delete(table_relationships).where(
                    (table_relationships.c.from_table == table_name) | (table_relationships.c.to_table == table_name)
                )
            )

    # --------------------------------------------------------------- metadata
    def register_dataset(
        self,
        table_name: str,
        display_name: str,
        source_type: str,
        columns: list[dict[str, Any]],
        row_count: int,
        original_filename: str | None = None,
        description: str | None = None,
    ) -> int:
        """Insert or replace the registry entry for a dataset table."""
        with self.engine.begin() as conn:
            conn.execute(delete(datasets).where(datasets.c.table_name == table_name))
            dataset_id = conn.execute(
                insert(datasets)
                .values(
                    table_name=table_name,
                    display_name=display_name,
                    source_type=source_type,
                    original_filename=original_filename,
                    description=description,
                    row_count=row_count,
                    column_count=len(columns),
                )
                .returning(datasets.c.id)
            ).scalar_one()
            if columns:
                conn.execute(
                    insert(dataset_columns),
                    [
                        {
                            "dataset_id": dataset_id,
                            "position": position,
                            "column_name": column["column_name"],
                            "original_name": column.get("original_name"),
                            "data_type": column["data_type"],
                            "is_primary_key": bool(column.get("is_primary_key")),
                            "null_count": int(column.get("null_count", 0)),
                        }
                        for position, column in enumerate(columns, start=1)
                    ],
                )
        return dataset_id

    def update_dataset_row_count(self, table_name: str, row_count: int) -> None:
        with self.engine.begin() as conn:
            conn.execute(update(datasets).where(datasets.c.table_name == table_name).values(row_count=row_count))

    def list_datasets(self) -> pd.DataFrame:
        with self.engine.connect() as conn:
            result = conn.execute(select(datasets).order_by(datasets.c.created_at.desc()))
            return pd.DataFrame(result.mappings().all(), columns=list(result.keys()))

    def get_dataset_columns(self, table_name: str) -> pd.DataFrame:
        stmt = (
            select(dataset_columns.c.column_name, dataset_columns.c.original_name, dataset_columns.c.data_type,
                   dataset_columns.c.is_primary_key, dataset_columns.c.null_count)
            .join(datasets, datasets.c.id == dataset_columns.c.dataset_id)
            .where(datasets.c.table_name == table_name)
            .order_by(dataset_columns.c.position)
        )
        with self.engine.connect() as conn:
            result = conn.execute(stmt)
            return pd.DataFrame(result.mappings().all(), columns=list(result.keys()))

    # ---------------------------------------------------------- relationships
    def save_relationships(self, relationships: Iterable[dict[str, Any]], source: str, replace_source: bool = False) -> int:
        rows = [dict(r, source=source) for r in relationships]
        with self.engine.begin() as conn:
            if replace_source:
                conn.execute(delete(table_relationships).where(table_relationships.c.source == source))
            saved = 0
            for row in rows:
                exists = conn.execute(
                    select(table_relationships.c.id).where(
                        (table_relationships.c.from_table == row["from_table"])
                        & (table_relationships.c.from_column == row["from_column"])
                        & (table_relationships.c.to_table == row["to_table"])
                        & (table_relationships.c.to_column == row["to_column"])
                    )
                ).first()
                if exists is None:
                    conn.execute(
                        insert(table_relationships).values(
                            from_table=row["from_table"],
                            from_column=row["from_column"],
                            to_table=row["to_table"],
                            to_column=row["to_column"],
                            source=row["source"],
                            confidence=float(row.get("confidence", 1.0)),
                        )
                    )
                    saved += 1
        return saved

    def list_relationships(self) -> list[dict[str, Any]]:
        with self.engine.connect() as conn:
            result = conn.execute(
                select(table_relationships).order_by(table_relationships.c.from_table, table_relationships.c.from_column)
            )
            return [dict(r) for r in result.mappings().all()]

    def delete_relationship(self, relationship_id: int) -> None:
        with self.engine.begin() as conn:
            conn.execute(delete(table_relationships).where(table_relationships.c.id == relationship_id))

    # ---------------------------------------------------------- query history
    def record_query(
        self,
        *,
        source: str,
        status: str,
        question: str | None = None,
        generated_sql: str | None = None,
        executed_sql: str | None = None,
        error_message: str | None = None,
        row_count: int | None = None,
        duration_ms: float | None = None,
        model: str | None = None,
        explanation: str | None = None,
    ) -> int | None:
        """Store one query execution. History failures never break the user's query."""
        try:
            with self.engine.begin() as conn:
                return conn.execute(
                    insert(query_history)
                    .values(
                        question=question,
                        generated_sql=generated_sql,
                        executed_sql=executed_sql,
                        source=source,
                        status=status,
                        error_message=error_message,
                        row_count=row_count,
                        duration_ms=duration_ms,
                        model=model,
                        explanation=explanation,
                    )
                    .returning(query_history.c.id)
                ).scalar_one()
        except SQLAlchemyError:
            return None

    def get_query_history(self, limit: int = 200, status: str | None = None, source: str | None = None,
                          search: str | None = None) -> pd.DataFrame:
        stmt = select(query_history).order_by(query_history.c.created_at.desc()).limit(limit)
        if status:
            stmt = stmt.where(query_history.c.status == status)
        if source:
            stmt = stmt.where(query_history.c.source == source)
        if search:
            pattern = f"%{search}%"
            stmt = stmt.where(query_history.c.question.ilike(pattern) | query_history.c.executed_sql.ilike(pattern))
        with self.engine.connect() as conn:
            result = conn.execute(stmt)
            return pd.DataFrame(result.mappings().all(), columns=list(result.keys()))

    def clear_query_history(self) -> None:
        with self.engine.begin() as conn:
            conn.execute(delete(query_history))

    def get_dashboard_stats(self) -> dict[str, Any]:
        tables = self.list_tables(with_counts=True)
        since = datetime.now(timezone.utc) - timedelta(days=30)
        with self.engine.connect() as conn:
            dataset_count = conn.execute(select(func.count()).select_from(datasets)).scalar() or 0
            query_count = conn.execute(select(func.count()).select_from(query_history)).scalar() or 0
            success_count = conn.execute(
                select(func.count()).select_from(query_history).where(query_history.c.status == "success")
            ).scalar() or 0
            avg_duration = conn.execute(
                select(func.avg(query_history.c.duration_ms)).where(query_history.c.status == "success")
            ).scalar()
            per_day = conn.execute(
                select(func.date_trunc("day", query_history.c.created_at).label("day"), query_history.c.status,
                       func.count().label("queries"))
                .where(query_history.c.created_at >= since)
                .group_by("day", query_history.c.status)
                .order_by("day")
            ).all()
        return {
            "dataset_count": int(dataset_count),
            "table_count": len(tables),
            "total_records": sum(t.row_count for t in tables),
            "query_count": int(query_count),
            "success_rate": (success_count / query_count) if query_count else None,
            "avg_duration_ms": float(avg_duration) if avg_duration is not None else None,
            "tables": tables,
            "queries_per_day": pd.DataFrame(per_day, columns=["day", "status", "queries"]),
        }
