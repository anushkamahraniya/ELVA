"""Input validation helpers shared by the upload, table-creation and SQL layers."""

from __future__ import annotations

import re
import unicodedata

IDENTIFIER_MAX_LENGTH = 63  # PostgreSQL NAMEDATALEN - 1
_VALID_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")

ALLOWED_UPLOAD_EXTENSIONS = {".csv", ".xlsx", ".xls"}

# Reserved words that cannot be used as bare identifiers in PostgreSQL.
POSTGRES_RESERVED_WORDS = frozenset(
    """
    all analyse analyze and any array as asc asymmetric authorization binary both case cast check
    collate collation column concurrently constraint create cross current_catalog current_date
    current_role current_schema current_time current_timestamp current_user default deferrable desc
    distinct do else end except false fetch for foreign freeze from full grant group having ilike in
    initially inner intersect into is isnull join lateral leading left like limit localtime
    localtimestamp natural not notnull null offset on only or order outer overlaps placing primary
    references returning right select session_user similar some symmetric system_user table
    tablesample then to trailing true union unique user using variadic verbose when where window with
    """.split()
)


class ValidationError(ValueError):
    """Raised when user input fails validation."""


def is_valid_identifier(name: str) -> bool:
    return bool(_VALID_IDENTIFIER.match(name or "")) and name not in POSTGRES_RESERVED_WORDS


def sanitize_identifier(raw: str, fallback: str = "column") -> str:
    """Turn arbitrary text (a CSV header, a file name) into a safe snake_case identifier.

    The result only contains ``[a-z0-9_]``, never starts with a digit, is at
    most 63 characters long and is not a reserved word.
    """
    text = unicodedata.normalize("NFKD", str(raw or "")).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", text)  # camelCase -> camel_Case
    text = re.sub(r"[^0-9a-zA-Z]+", "_", text).strip("_").lower()
    text = re.sub(r"_+", "_", text)
    if not text:
        text = fallback
    if text[0].isdigit():
        text = f"{fallback}_{text}"
    text = text[:IDENTIFIER_MAX_LENGTH].rstrip("_") or fallback
    if text in POSTGRES_RESERVED_WORDS:
        text = f"{text}_"[:IDENTIFIER_MAX_LENGTH]
    return text


def deduplicate_names(names: list[str]) -> list[str]:
    """Make a list of identifiers unique by appending ``_2``, ``_3`` ... to repeats."""
    seen: dict[str, int] = {}
    used: set[str] = set()
    result: list[str] = []
    for name in names:
        candidate = name
        if candidate in used:
            counter = seen.get(name, 1)
            while True:
                counter += 1
                suffix = f"_{counter}"
                candidate = f"{name[: IDENTIFIER_MAX_LENGTH - len(suffix)]}{suffix}"
                if candidate not in used:
                    break
            seen[name] = counter
        used.add(candidate)
        result.append(candidate)
    return result


def validate_table_name(name: str) -> str:
    """Validate a user-chosen table name, returning it unchanged when valid."""
    if not name:
        raise ValidationError("Table name is required.")
    if not is_valid_identifier(name):
        raise ValidationError(
            "Table names must start with a letter or underscore, contain only lowercase letters, "
            "digits and underscores, be at most 63 characters and not be a SQL reserved word."
        )
    if name.startswith("pg_"):
        raise ValidationError("Table names starting with 'pg_' are reserved by PostgreSQL.")
    return name


def validate_upload_filename(filename: str) -> str:
    """Return the lowercase extension of an uploaded file, or raise if unsupported."""
    lowered = (filename or "").lower()
    for extension in ALLOWED_UPLOAD_EXTENSIONS:
        if lowered.endswith(extension):
            return extension
    raise ValidationError(
        f"Unsupported file type for '{filename}'. Upload a CSV (.csv) or Excel (.xlsx, .xls) file."
    )
