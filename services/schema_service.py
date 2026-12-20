"""Schema awareness for the Text-to-SQL engine.

* Builds a snapshot of every table, column, type, primary key and row count.
* Discovers relationships between tables: declared foreign keys, plus
  relationships inferred from naming conventions (``orders.customer_id`` ->
  ``customers.customer_id``) that are confirmed by checking that the values
  actually overlap. Uploaded CSVs have no foreign keys, so inference is what
  lets the LLM write correct multi-table joins.
* Picks the tables relevant to a question and renders a compact schema
  description for the prompt. Only metadata is sent to the LLM; sample values
  are limited to low-cardinality text columns whose names do not look
  sensitive, and can be switched off entirely.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from services.database_service import ColumnInfo, DatabaseService

SENSITIVE_NAME_PATTERN = re.compile(
    r"(name|email|e_mail|phone|mobile|address|street|zip|postal|ssn|social|passport|password|passwd|"
    r"secret|token|card|iban|account|dob|birth|salary|income|ip_address|national_id|tax)",
    re.IGNORECASE,
)
TEXT_TYPES = {"text", "character varying", "character", "varchar", "char"}
INTEGER_TYPES = {"integer", "bigint", "smallint"}
MAX_CATEGORICAL_VALUES = 12
MIN_RELATIONSHIP_CONFIDENCE = 0.8

STOP_WORDS = {
    "the", "a", "an", "of", "by", "for", "in", "on", "and", "or", "to", "with", "show", "me", "list", "what",
    "which", "who", "how", "many", "much", "is", "are", "was", "were", "top", "each", "per", "all", "give",
    "find", "get", "total", "average", "avg", "sum", "count", "number", "highest", "lowest", "most", "least",
    "from", "between", "than", "more", "less", "their", "its", "has", "have", "do", "does", "did", "be",
}


@dataclass
class TableSchema:
    name: str
    columns: list[ColumnInfo]
    row_count: int = 0
    sample_values: dict[str, list[Any]] = field(default_factory=dict)

    @property
    def column_names(self) -> list[str]:
        return [c.name for c in self.columns]

    @property
    def primary_keys(self) -> list[str]:
        return [c.name for c in self.columns if c.is_primary_key]


@dataclass(frozen=True)
class Relationship:
    from_table: str
    from_column: str
    to_table: str
    to_column: str
    source: str = "inferred"
    confidence: float = 1.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "from_table": self.from_table,
            "from_column": self.from_column,
            "to_table": self.to_table,
            "to_column": self.to_column,
            "confidence": self.confidence,
        }

    def describe(self) -> str:
        return f"{self.from_table}.{self.from_column} -> {self.to_table}.{self.to_column}"


@dataclass
class SchemaSnapshot:
    tables: dict[str, TableSchema]
    relationships: list[Relationship]

    def column_map(self) -> dict[str, list[str]]:
        return {name: table.column_names for name, table in self.tables.items()}


# --------------------------------------------------------------------- helpers
def _singular_forms(word: str) -> set[str]:
    forms = {word}
    if word.endswith("ies"):
        forms.add(word[:-3] + "y")
    if word.endswith("es"):
        forms.add(word[:-2])
    if word.endswith("s"):
        forms.add(word[:-1])
    return forms


def _plural_forms(word: str) -> set[str]:
    forms = {word, word + "s", word + "es"}
    if word.endswith("y"):
        forms.add(word[:-1] + "ies")
    return forms


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    tokens: set[str] = set()
    for word in words:
        if word in STOP_WORDS or len(word) < 2:
            continue
        tokens |= _singular_forms(word)
    return tokens


def _type_family(data_type: str) -> str:
    data_type = data_type.lower()
    if data_type in INTEGER_TYPES or data_type in {"numeric", "double precision", "real"}:
        return "number"
    if data_type in TEXT_TYPES:
        return "text"
    return data_type


# --------------------------------------------------------------------- service
class SchemaService:
    def __init__(self, db: DatabaseService):
        self.db = db

    def get_snapshot(self, include_samples: bool = False, include_counts: bool = True) -> SchemaSnapshot:
        columns_by_table = self.db.get_all_columns()
        counts = {t.name: t.row_count for t in self.db.list_tables(with_counts=include_counts)}
        tables = {
            name: TableSchema(name=name, columns=columns, row_count=counts.get(name, 0))
            for name, columns in columns_by_table.items()
        }
        if include_samples:
            for table in tables.values():
                table.sample_values = self.categorical_samples(table)
        relationships = self.get_relationships(tables)
        return SchemaSnapshot(tables=tables, relationships=relationships)

    def categorical_samples(self, table: TableSchema) -> dict[str, list[Any]]:
        """Distinct values of low-cardinality, non-sensitive text columns."""
        samples: dict[str, list[Any]] = {}
        for column in table.columns:
            if column.data_type.lower() not in TEXT_TYPES or SENSITIVE_NAME_PATTERN.search(column.name):
                continue
            if column.is_primary_key or column.name.endswith("_id"):
                continue
            values = self.db.distinct_values(table.name, column.name, MAX_CATEGORICAL_VALUES + 1)
            if 0 < len(values) <= MAX_CATEGORICAL_VALUES:
                samples[column.name] = sorted(str(v) for v in values)
        return samples

    # ------------------------------------------------------------ relationships
    def get_relationships(self, tables: dict[str, TableSchema]) -> list[Relationship]:
        """Declared FKs plus stored (inferred/manual) relationships for existing tables."""
        found: dict[tuple[str, str, str, str], Relationship] = {}
        for from_table, from_column, to_table, to_column in self.db.get_declared_foreign_keys():
            key = (from_table, from_column, to_table, to_column)
            found[key] = Relationship(*key, source="declared", confidence=1.0)
        for row in self.db.list_relationships():
            key = (row["from_table"], row["from_column"], row["to_table"], row["to_column"])
            if key in found:
                continue
            if row["from_table"] in tables and row["to_table"] in tables:
                found[key] = Relationship(*key, source=row["source"], confidence=float(row["confidence"]))
        return sorted(found.values(), key=lambda r: (r.from_table, r.from_column))

    @staticmethod
    def candidate_relationships(tables: dict[str, TableSchema]) -> list[Relationship]:
        """Relationships suggested purely by naming conventions and compatible types."""
        candidates: list[Relationship] = []
        for table in tables.values():
            for column in table.columns:
                name = column.name.lower()
                if not (name.endswith("_id") or (name.endswith("id") and len(name) > 2)):
                    continue
                if column.is_primary_key and len(table.primary_keys) == 1:
                    continue  # a table's own key is not a reference to another table
                base = name[:-3] if name.endswith("_id") else name[:-2]
                for other in tables.values():
                    if other.name == table.name:
                        continue
                    table_matches = other.name.lower() in _plural_forms(base) or base in _singular_forms(other.name.lower())
                    target = None
                    if table_matches:
                        other_columns = {c.name.lower(): c for c in other.columns}
                        for candidate in (name, "id", *[pk.lower() for pk in other.primary_keys]):
                            if candidate in other_columns:
                                target = other_columns[candidate]
                                break
                    elif name in other.primary_keys and len(other.primary_keys) == 1:
                        target = next(c for c in other.columns if c.name == name)
                    if target is None or _type_family(target.data_type) != _type_family(column.data_type):
                        continue
                    candidates.append(Relationship(table.name, column.name, other.name, target.name))
        return candidates

    def detect_relationships(self, persist: bool = True) -> list[Relationship]:
        """Infer relationships and keep those whose values really match (>= 80%)."""
        snapshot_tables = {
            name: TableSchema(name=name, columns=columns) for name, columns in self.db.get_all_columns().items()
        }
        confirmed: list[Relationship] = []
        for candidate in self.candidate_relationships(snapshot_tables):
            total, matched = self.db.value_overlap(
                candidate.from_table, candidate.from_column, candidate.to_table, candidate.to_column
            )
            if total == 0:
                continue
            confidence = matched / total
            if confidence >= MIN_RELATIONSHIP_CONFIDENCE:
                confirmed.append(
                    Relationship(candidate.from_table, candidate.from_column, candidate.to_table, candidate.to_column,
                                 source="inferred", confidence=round(confidence, 3))
                )
        if persist:
            self.db.save_relationships([r.as_dict() for r in confirmed], source="inferred", replace_source=True)
        return confirmed

    # -------------------------------------------------------- relevance + prompt
    @staticmethod
    def select_relevant_tables(question: str, snapshot: SchemaSnapshot, max_tables: int = 8) -> list[str]:
        """Rank tables by overlap with the question, then add directly related tables for joins."""
        if len(snapshot.tables) <= max_tables:
            return sorted(snapshot.tables)
        question_tokens = _tokens(question)
        scores: dict[str, float] = {}
        for name, table in snapshot.tables.items():
            table_tokens = _tokens(name.replace("_", " "))
            score = 3.0 * len(question_tokens & table_tokens)
            for column in table.column_names:
                score += 1.0 * len(question_tokens & _tokens(column.replace("_", " ")))
            for values in table.sample_values.values():
                score += 0.5 * len(question_tokens & _tokens(" ".join(values)))
            scores[name] = score

        ranked = [name for name, score in sorted(scores.items(), key=lambda kv: -kv[1]) if score > 0]
        if not ranked:
            ranked = sorted(snapshot.tables, key=lambda n: -snapshot.tables[n].row_count)[:max_tables]
        selected: list[str] = []
        for name in ranked[: max(1, max_tables // 2)]:
            selected.append(name)
        # Pull in neighbours so the model can join through bridge tables.
        for relationship in snapshot.relationships:
            for a, b in ((relationship.from_table, relationship.to_table), (relationship.to_table, relationship.from_table)):
                if a in selected and b not in selected and len(selected) < max_tables:
                    selected.append(b)
        for name in ranked:
            if len(selected) >= max_tables:
                break
            if name not in selected:
                selected.append(name)
        return selected

    @staticmethod
    def build_schema_prompt(snapshot: SchemaSnapshot, table_names: list[str] | None = None,
                            include_samples: bool = True, data_schema: str | None = None) -> str:
        names = table_names or sorted(snapshot.tables)
        references: dict[tuple[str, str], str] = {}
        for r in snapshot.relationships:
            references[(r.from_table, r.from_column)] = f"{r.to_table}.{r.to_column}"

        lines: list[str] = []
        if data_schema:
            lines.append(f"PostgreSQL schema: {data_schema} (already on the search_path; use bare table names)")
            lines.append("")
        for name in names:
            table = snapshot.tables.get(name)
            if table is None:
                continue
            lines.append(f"TABLE {name} ({table.row_count:,} rows)")
            for column in table.columns:
                tags = []
                if column.is_primary_key:
                    tags.append("PRIMARY KEY")
                if (name, column.name) in references:
                    tags.append(f"REFERENCES {references[(name, column.name)]}")
                if include_samples and column.name in table.sample_values:
                    values = ", ".join(repr(v) for v in table.sample_values[column.name])
                    tags.append(f"values: {values}")
                suffix = f"  -- {'; '.join(tags)}" if tags else ""
                lines.append(f"  {column.name} {column.data_type.upper()}{suffix}")
            lines.append("")

        relevant = [r for r in snapshot.relationships if r.from_table in names and r.to_table in names]
        if relevant:
            lines.append("RELATIONSHIPS (join paths):")
            for r in relevant:
                lines.append(f"  {r.describe()}  [{r.source}]")
        return "\n".join(lines).strip()
