"""The Text-to-SQL engine.

Pipeline for a natural-language question::

    schema snapshot  ->  relevant tables (+ join neighbours)  ->  prompt
        ->  LLM (structured JSON)  ->  SQL validator  ->  read-only execution
        ->  on validation / execution error: feed the error back to the LLM
            and retry (self-correction, up to ``max_repair_attempts``)
        ->  query history

The same :class:`QueryRunner` is used by the SQL editor, so hand-written SQL
gets exactly the same validation, limits and history tracking.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from config import Settings
from services.database_service import (
    DatabaseConnectionError,
    DatabaseService,
    QueryExecutionError,
    QueryResult,
    QueryTimeoutError,
)
from services.llm_service import LLMClient, LLMError
from services.schema_service import SchemaService, SchemaSnapshot
from services.sql_validator import SQLValidator, ValidationResult
from utils.helpers import timer

CHART_TYPES = ["bar", "line", "pie", "scatter", "kpi", "table"]

GENERATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "can_answer": {
            "type": "boolean",
            "description": "False if the question cannot be answered from the given tables.",
        },
        "sql": {"type": "string", "description": "A single PostgreSQL SELECT statement, or empty string."},
        "explanation": {"type": "string", "description": "2-4 plain-English sentences describing what the query does."},
        "tables_used": {"type": "array", "items": {"type": "string"}},
        "assumptions": {"type": "string", "description": "Assumptions made about ambiguous terms, or empty string."},
        "chart_type": {"type": "string", "enum": CHART_TYPES},
    },
    "required": ["can_answer", "sql", "explanation", "tables_used", "assumptions", "chart_type"],
    "additionalProperties": False,
}

EXPLANATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "steps": {"type": "array", "items": {"type": "string"}},
        "tables": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": {"type": "string"}, "role": {"type": "string"}},
                "required": ["name", "role"],
                "additionalProperties": False,
            },
        },
        "joins": {"type": "string"},
        "aggregations": {"type": "string"},
        "filters_and_sorting": {"type": "string"},
        "interpretation": {"type": "string"},
    },
    "required": ["summary", "steps", "tables", "joins", "aggregations", "filters_and_sorting", "interpretation"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """You are an expert data analyst who writes PostgreSQL queries.
Convert the user's question into ONE read-only PostgreSQL SELECT statement over the schema provided.

Rules:
- Use only the tables and columns listed in the schema. Never invent tables or columns.
- Only SELECT (WITH ... SELECT is fine). Never write INSERT/UPDATE/DELETE/DDL or call system functions.
- When the question needs data from several tables, JOIN them using the RELATIONSHIPS / REFERENCES listed.
  Give every table a short alias and qualify every column with it when more than one table is used.
- If several tables have a column with the same name (e.g. region), use the one belonging to the entity the
  question is about (sales/revenue by region -> the customer's region) and state the choice in assumptions.
- Use clear column aliases in snake_case for computed values (e.g. total_revenue, order_month).
- Revenue / sales amounts are usually quantity * unit price (minus discounts when such a column exists),
  unless an explicit amount column exists.
- For trends over time use date_trunc('month', <date column>) (or week/day/year) and ORDER BY the period.
- For "top N" questions ORDER BY the measure DESC and LIMIT N. Otherwise do not add a LIMIT.
- Round averages and money to 2 decimals with ROUND(<expr>::numeric, 2).
- Text comparisons on categorical values must match the listed example values; use ILIKE for fuzzy matches.
- Do not SELECT * from large tables; select the columns the question needs.
- If the question cannot be answered with this schema, set can_answer=false, sql="" and explain why.
- chart_type: line for time series, bar for category comparisons, pie for share-of-total with few categories,
  scatter for two numeric measures, kpi for a single-row answer, table otherwise.
"""

EXPLAIN_SYSTEM_PROMPT = """You explain SQL queries to non-technical business users in simple English.
Be concrete: refer to the actual tables, columns and values in the query. Keep each field short.
- summary: one or two sentences on what the query answers.
- steps: the logical order the database evaluates the query (FROM/JOIN, WHERE, GROUP BY, HAVING, SELECT, ORDER BY, LIMIT).
- tables: each table involved and why it is needed.
- joins: why each JOIN is required and what the join condition matches (or "No joins.").
- aggregations: what GROUP BY and each aggregate function (SUM, COUNT, AVG, ...) do here (or "No aggregation.").
- filters_and_sorting: WHERE / HAVING / ORDER BY / LIMIT in plain words (or "None.").
- interpretation: how to read one row of the result and any caveats.
"""


@dataclass
class Attempt:
    sql: str
    stage: str  # validation | execution | success | timeout
    error: str | None = None


@dataclass
class AskResult:
    question: str
    status: str  # success | error | rejected | timeout | unanswerable
    sql: str = ""
    executed_sql: str = ""
    explanation: str = ""
    assumptions: str = ""
    chart_type: str = "table"
    tables_used: list[str] = field(default_factory=list)
    relevant_tables: list[str] = field(default_factory=list)
    attempts: list[Attempt] = field(default_factory=list)
    result: QueryResult | None = None
    error: str | None = None
    llm_ms: float = 0.0
    history_id: int | None = None


@dataclass
class RunResult:
    status: str  # success | error | rejected | timeout
    sql: str
    executed_sql: str = ""
    validation: ValidationResult | None = None
    result: QueryResult | None = None
    error: str | None = None
    history_id: int | None = None


class QueryRunner:
    """Validate + execute + record. Used by both the AI engine and the SQL editor."""

    def __init__(self, db: DatabaseService, settings: Settings, max_rows: int | None = None,
                 timeout_seconds: int | None = None):
        self.db = db
        self.settings = settings
        self.max_rows = max_rows or settings.max_result_rows
        self.timeout_seconds = timeout_seconds or settings.query_timeout_seconds

    def validator(self, snapshot: SchemaSnapshot) -> SQLValidator:
        return SQLValidator(snapshot.column_map(), data_schema=self.db.data_schema, max_rows=self.max_rows)

    def run(self, sql: str, snapshot: SchemaSnapshot, *, source: str, question: str | None = None,
            generated_sql: str | None = None, model: str | None = None, explanation: str | None = None,
            record: bool = True) -> RunResult:
        validation = self.validator(snapshot).validate(sql)
        outcome = RunResult(status="rejected", sql=sql, validation=validation)
        if not validation.is_valid:
            outcome.error = validation.error_message
        else:
            outcome.executed_sql = validation.sql
            try:
                outcome.result = self.db.execute_read_only(validation.sql, self.max_rows, self.timeout_seconds)
                outcome.status = "success"
            except QueryTimeoutError as error:
                outcome.status, outcome.error = "timeout", str(error)
            except (QueryExecutionError, DatabaseConnectionError) as error:
                outcome.status, outcome.error = "error", str(error)

        if record:
            outcome.history_id = self.db.record_query(
                source=source,
                status=outcome.status,
                question=question,
                generated_sql=generated_sql,
                executed_sql=outcome.executed_sql or sql,
                error_message=outcome.error,
                row_count=outcome.result.row_count if outcome.result else None,
                duration_ms=outcome.result.duration_ms if outcome.result else None,
                model=model,
                explanation=explanation,
            )
        return outcome


class TextToSQLEngine:
    def __init__(self, db: DatabaseService, llm: LLMClient, settings: Settings, *,
                 share_sample_values: bool | None = None, max_repair_attempts: int | None = None,
                 max_rows: int | None = None, timeout_seconds: int | None = None):
        self.db = db
        self.llm = llm
        self.settings = settings
        self.schema_service = SchemaService(db)
        self.runner = QueryRunner(db, settings, max_rows=max_rows, timeout_seconds=timeout_seconds)
        self.share_sample_values = settings.share_sample_values if share_sample_values is None else share_sample_values
        self.max_repair_attempts = settings.max_repair_attempts if max_repair_attempts is None else max_repair_attempts

    # ------------------------------------------------------------------ prompts
    @staticmethod
    def _history_block(history: list[dict[str, str]] | None) -> str:
        if not history:
            return ""
        lines = ["Earlier questions in this conversation (for follow-up context):"]
        for turn in history[-3:]:
            lines.append(f"- Q: {turn.get('question', '')}\n  SQL: {turn.get('sql', '')}")
        return "\n".join(lines) + "\n\n"

    def build_user_prompt(self, question: str, schema_text: str, history: list[dict[str, str]] | None = None,
                          previous_sql: str | None = None, previous_error: str | None = None) -> str:
        prompt = f"SCHEMA:\n{schema_text}\n\n{self._history_block(history)}QUESTION: {question}\n"
        if previous_sql is not None:
            prompt += (
                "\nYour previous SQL failed. Fix it and return a corrected query.\n"
                f"PREVIOUS SQL:\n{previous_sql}\n\nERROR:\n{previous_error}\n"
            )
        return prompt

    # --------------------------------------------------------------------- ask
    def ask(self, question: str, history: list[dict[str, str]] | None = None) -> AskResult:
        question = (question or "").strip()
        result = AskResult(question=question, status="error")
        if not question:
            result.error = "Please enter a question."
            return result

        snapshot = self.schema_service.get_snapshot(include_samples=self.share_sample_values)
        if not snapshot.tables:
            result.error = "The database has no tables yet. Upload a dataset or create a table first."
            return result

        result.relevant_tables = self.schema_service.select_relevant_tables(question, snapshot)
        schema_text = self.schema_service.build_schema_prompt(
            snapshot, result.relevant_tables, include_samples=self.share_sample_values,
            data_schema=self.db.data_schema,
        )

        previous_sql: str | None = None
        previous_error: str | None = None
        for _ in range(1 + self.max_repair_attempts):
            user_prompt = self.build_user_prompt(question, schema_text, history, previous_sql, previous_error)
            elapsed = {"ms": 0.0}
            try:
                with timer() as elapsed:
                    reply = self.llm.complete_json(SYSTEM_PROMPT, user_prompt, "sql_query", GENERATION_SCHEMA)
            except LLMError as error:
                result.llm_ms += elapsed["ms"]
                result.error = str(error)
                result.status = "error"
                break
            result.llm_ms += elapsed["ms"]

            result.explanation = reply.get("explanation", "")
            result.assumptions = reply.get("assumptions", "")
            result.chart_type = reply.get("chart_type", "table") if reply.get("chart_type") in CHART_TYPES else "table"
            result.tables_used = list(reply.get("tables_used") or [])
            sql = (reply.get("sql") or "").strip()

            if not reply.get("can_answer", True) or not sql:
                result.status = "unanswerable"
                result.error = result.explanation or "The question cannot be answered from the available tables."
                result.sql = ""
                self.db.record_query(source="ai", status="rejected", question=question,
                                     error_message=result.error, model=self.llm.model)
                return result

            result.sql = sql
            run = self.runner.run(sql, snapshot, source="ai", question=question, generated_sql=sql,
                                  model=self.llm.model, explanation=result.explanation, record=False)
            stage = {"rejected": "validation", "error": "execution"}.get(run.status, run.status)
            result.attempts.append(Attempt(sql=sql, stage=stage, error=run.error))
            result.status = run.status
            result.error = run.error
            result.executed_sql = run.executed_sql
            result.result = run.result
            if run.status in {"success", "timeout"}:
                break
            previous_sql, previous_error = sql, run.error

        result.history_id = self.db.record_query(
            source="ai",
            status=result.status,
            question=question,
            generated_sql=result.sql or None,
            executed_sql=result.executed_sql or result.sql or None,
            error_message=result.error if result.status != "success" else None,
            row_count=result.result.row_count if result.result else None,
            duration_ms=result.result.duration_ms if result.result else None,
            model=self.llm.model,
            explanation=result.explanation,
        )
        return result

    # ----------------------------------------------------------------- explain
    def explain(self, sql: str, question: str | None = None) -> dict[str, Any]:
        """Detailed plain-English explanation of a query (tables, joins, aggregation, interpretation)."""
        snapshot = self.schema_service.get_snapshot(include_samples=False, include_counts=False)
        validation = self.runner.validator(snapshot).validate(sql)
        tables = validation.tables or sorted(snapshot.tables)
        schema_text = self.schema_service.build_schema_prompt(snapshot, tables, include_samples=False)
        user_prompt = f"SCHEMA:\n{schema_text}\n\n"
        if question:
            user_prompt += f"ORIGINAL QUESTION: {question}\n\n"
        user_prompt += f"SQL TO EXPLAIN:\n{sql}\n"
        return self.llm.complete_json(EXPLAIN_SYSTEM_PROMPT, user_prompt, "sql_explanation", EXPLANATION_SCHEMA)
