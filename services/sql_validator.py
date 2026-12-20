"""Static validation of SQL before it reaches the database.

Defence in depth for the AI / editor query path:

1. The query is parsed with sqlglot (PostgreSQL dialect). Unparseable SQL is rejected.
2. Exactly one statement is allowed, and it must be a SELECT / WITH ... SELECT /
   set operation. Any write, DDL, COPY, SET, GRANT etc. node anywhere in the
   tree is rejected, as are ``SELECT ... INTO`` and ``FOR UPDATE`` locks.
3. Dangerous server functions (``pg_sleep``, ``pg_read_file``, ``dblink`` ...)
   are blocked.
4. Every referenced table must exist in the data schema (system catalogs and
   other schemas are rejected), and qualified column references are checked
   against the real columns.
5. A row limit is enforced on the outermost query.

The database layer adds the remaining guarantees: a read-only role, READ ONLY
transactions and a statement timeout.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError

DIALECT = "postgres"

FORBIDDEN_NODE_TYPES: tuple[type[exp.Expression], ...] = tuple(
    node
    for node in (
        getattr(exp, name, None)
        for name in (
            "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterColumn", "TruncateTable",
            "Command", "Copy", "Set", "Grant", "Revoke", "Transaction", "Commit", "Rollback", "Use",
            "LoadData", "Analyze", "Pragma", "Cache", "Uncache", "Refresh", "Comment", "Kill", "Into", "Lock",
        )
    )
    if node is not None
)

BLOCKED_FUNCTIONS = {
    "pg_sleep", "pg_sleep_for", "pg_sleep_until", "pg_read_file", "pg_read_binary_file", "pg_ls_dir",
    "pg_stat_file", "pg_terminate_backend", "pg_cancel_backend", "pg_reload_conf", "pg_rotate_logfile",
    "pg_promote", "pg_switch_wal", "pg_create_restore_point", "pg_advisory_lock", "pg_try_advisory_lock",
    "lo_import", "lo_export", "lo_unlink", "lo_create", "lo_get", "lo_put", "dblink", "dblink_exec",
    "dblink_connect", "set_config", "current_setting", "query_to_xml", "query_to_xml_and_xmlschema",
    "table_to_xml", "schema_to_xml", "database_to_xml", "cursor_to_xml", "txid_current", "nextval", "setval",
    "pg_notify", "pg_logical_emit_message",
}
BLOCKED_FUNCTION_PREFIXES = ("pg_", "lo_", "dblink")

SYSTEM_SCHEMAS = {"pg_catalog", "information_schema", "pg_toast"}

WRITE_KEYWORDS = re.compile(
    r"\b(insert\s+into|update\s+\w+\s+set|delete\s+from|merge\s+into|drop\s+(?:table|schema|database|view|index|role|user|function)|"
    r"alter\s+(?:table|schema|database|role|user|system)|create\s+(?:table|schema|database|role|user|function|extension|index|view)|"
    r"truncate\s+(?:table\s+)?\w+|grant\s+\w+|revoke\s+\w+|copy\s+\w+\s+(?:from|to)|vacuum|reindex)\b",
    re.IGNORECASE,
)


@dataclass
class ValidationResult:
    is_valid: bool
    sql: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    tables: list[str] = field(default_factory=list)

    @property
    def error_message(self) -> str:
        return " ".join(self.errors)


def _strip_sql(sql: str) -> str:
    return (sql or "").strip().rstrip(";").strip()


def _strip_literals_and_comments(sql: str) -> str:
    """Remove string literals, quoted identifiers and comments (for keyword scanning)."""
    sql = re.sub(r"--[^\n]*", " ", sql)
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    sql = re.sub(r"\$([A-Za-z_]*)\$.*?\$\1\$", "''", sql, flags=re.DOTALL)  # dollar-quoted strings
    sql = re.sub(r"'(?:[^']|'')*'", "''", sql)
    sql = re.sub(r'"(?:[^"]|"")*"', '""', sql)
    return sql


def _function_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name or "").lower()
    try:
        return node.sql_name().lower()
    except Exception:  # noqa: BLE001
        return type(node).__name__.lower()


class SQLValidator:
    """Validates SQL against a schema: ``{table_name: [column names]}``."""

    def __init__(self, schema: dict[str, list[str]], data_schema: str = "user_data", max_rows: int = 1000):
        self.schema = {table.lower(): {c.lower() for c in columns} for table, columns in schema.items()}
        self.data_schema = data_schema.lower()
        self.max_rows = max_rows

    # ----------------------------------------------------------------- public
    def validate(self, sql: str) -> ValidationResult:
        cleaned = _strip_sql(sql)
        result = ValidationResult(is_valid=False, sql=cleaned)
        if not cleaned:
            result.errors.append("The SQL query is empty.")
            return result

        try:
            statements = [s for s in sqlglot.parse(cleaned, read=DIALECT) if s is not None]
        except (ParseError, TokenError) as error:
            result.errors.append(f"The SQL could not be parsed: {self._short_parse_error(error)}")
            return result

        if len(statements) != 1:
            result.errors.append("Only a single SQL statement is allowed (no ';'-separated statements).")
            return result
        tree = statements[0]

        if not isinstance(tree, exp.Query):
            result.errors.append(
                f"Only read-only SELECT queries are allowed; got a {type(tree).__name__.upper()} statement."
            )
            return result

        self._check_forbidden_nodes(tree, result)
        self._check_functions(tree, result)
        self._check_tables_and_columns(tree, result)
        self._check_keywords(cleaned, result)

        if result.errors:
            return result
        result.sql = self.enforce_row_limit(cleaned, tree)
        result.is_valid = True
        return result

    def enforce_row_limit(self, sql: str, tree: exp.Expression | None = None) -> str:
        """Ensure the outermost query returns at most ``max_rows + 1`` rows.

        The extra row lets the caller detect truncation. The original SQL text is
        kept when possible (a LIMIT clause is appended); it is only re-generated
        by sqlglot when an existing LIMIT is larger than the cap.
        """
        tree = tree or sqlglot.parse_one(sql, read=DIALECT)
        cap = self.max_rows + 1
        limit_node = tree.args.get("limit")
        if limit_node is None:
            if tree.args.get("offset") is not None or tree.args.get("fetch") is not None:
                return tree.limit(cap).sql(dialect=DIALECT)
            return f"{sql}\nLIMIT {cap}"
        expression = limit_node.args.get("expression")
        if isinstance(expression, exp.Literal) and expression.is_int and int(expression.this) <= cap:
            return sql
        return tree.limit(cap).sql(dialect=DIALECT)

    # ---------------------------------------------------------------- checks
    @staticmethod
    def _short_parse_error(error: Exception) -> str:
        errors = getattr(error, "errors", None)
        if errors:
            first = errors[0]
            return f"{first.get('description', 'syntax error')} near '{first.get('highlight', '')}'"
        return str(error).splitlines()[0]

    def _check_forbidden_nodes(self, tree: exp.Expression, result: ValidationResult) -> None:
        for node in tree.walk():
            if isinstance(node, FORBIDDEN_NODE_TYPES):
                kind = type(node).__name__.upper()
                if kind == "INTO":
                    result.errors.append("SELECT ... INTO creates a table and is not allowed.")
                elif kind == "LOCK":
                    result.errors.append("Row-locking clauses (FOR UPDATE / FOR SHARE) are not allowed.")
                else:
                    result.errors.append(f"{kind} operations are not allowed; only read-only SELECT queries can run.")
                return

    def _check_functions(self, tree: exp.Expression, result: ValidationResult) -> None:
        for node in tree.find_all(exp.Func):
            name = _function_name(node)
            if name in BLOCKED_FUNCTIONS or name.startswith(BLOCKED_FUNCTION_PREFIXES):
                result.errors.append(f"The function '{name}' is not allowed.")

    def _check_keywords(self, sql: str, result: ValidationResult) -> None:
        """Belt-and-braces scan for write keywords outside literals and comments."""
        if result.errors:
            return
        match = WRITE_KEYWORDS.search(_strip_literals_and_comments(sql))
        if match:
            keyword = " ".join(match.group(1).split()[:2]).upper()
            result.errors.append(f"'{keyword}' is not allowed in read-only queries.")

    def _check_tables_and_columns(self, tree: exp.Expression, result: ValidationResult) -> None:
        cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
        alias_to_table: dict[str, str] = {}
        derived_aliases: set[str] = set(cte_names)
        referenced: list[str] = []

        for table in tree.find_all(exp.Table):
            name = (table.name or "").lower()
            schema = (table.db or "").lower()
            if not name:
                continue  # table-valued function such as generate_series()
            if schema in SYSTEM_SCHEMAS or name.startswith("pg_") or (not schema and name in {"information_schema"}):
                result.errors.append(f"Access to system catalog '{table.sql(dialect=DIALECT)}' is not allowed.")
                continue
            if table.catalog:
                result.errors.append(f"Cross-database reference '{table.sql(dialect=DIALECT)}' is not allowed.")
                continue
            if schema and schema != self.data_schema:
                result.errors.append(
                    f"Table '{schema}.{name}' is outside the data schema '{self.data_schema}'."
                )
                continue
            if not schema and name in cte_names:
                alias = (table.alias or name).lower()
                derived_aliases.add(alias)
                continue
            if name not in self.schema:
                result.errors.append(f"Unknown table '{name}'.{self._suggest(name, self.schema.keys())}")
                continue
            if name not in referenced:
                referenced.append(name)
            alias_to_table[(table.alias or name).lower()] = name

        for subquery in tree.find_all(exp.Subquery):
            if subquery.alias:
                derived_aliases.add(subquery.alias.lower())

        result.tables = referenced
        if result.errors:
            return

        # Names that are legitimately column-like without being base-table columns.
        output_aliases = {a.alias.lower() for a in tree.find_all(exp.Alias) if a.alias}
        for table_alias in tree.find_all(exp.TableAlias):
            for column in table_alias.columns:
                output_aliases.add(column.name.lower())
        all_known_columns = set().union(*(self.schema[t] for t in referenced)) if referenced else set()
        has_derived = bool(derived_aliases)

        for column in tree.find_all(exp.Column):
            column_name = (column.name or "").lower()
            if not column_name or isinstance(column.this, exp.Star):
                continue
            qualifier = (column.table or "").lower()
            if qualifier:
                if qualifier in derived_aliases:
                    continue
                table_name = alias_to_table.get(qualifier)
                if table_name is None:
                    result.errors.append(f"Unknown table or alias '{qualifier}' in '{column.sql(dialect=DIALECT)}'.")
                elif column_name not in self.schema[table_name]:
                    result.errors.append(
                        f"Column '{column_name}' does not exist in table '{table_name}'."
                        f"{self._suggest(column_name, self.schema[table_name])}"
                    )
            elif not has_derived and column_name not in all_known_columns and column_name not in output_aliases:
                result.errors.append(
                    f"Column '{column_name}' was not found in the referenced tables ({', '.join(referenced) or 'none'})."
                    f"{self._suggest(column_name, all_known_columns)}"
                )

    @staticmethod
    def _suggest(name: str, candidates) -> str:
        import difflib

        matches = difflib.get_close_matches(name, list(candidates), n=1, cutoff=0.6)
        return f" Did you mean '{matches[0]}'?" if matches else ""
