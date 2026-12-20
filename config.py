"""Application configuration.

Values are read from environment variables (optionally loaded from a local
``.env`` file) and, when running on Streamlit Community Cloud, from
``st.secrets``. Nothing sensitive is hard-coded here.
"""

from __future__ import annotations

import os
import re
import ssl
from dataclasses import dataclass, field
from typing import Any

from dotenv import load_dotenv
from sqlalchemy.engine import make_url

load_dotenv()

# Query-string options understood by libpq (psycopg) that the pure-Python
# pg8000 driver does not accept. Hosted providers such as Neon or Supabase put
# these in their connection strings, so we translate/strip them.
_LIBPQ_ONLY_OPTIONS = {"sslmode", "channel_binding", "sslrootcert", "sslcert", "sslkey", "options", "gssencmode", "target_session_attrs"}
_SSL_REQUIRED_MODES = {"require", "verify-ca", "verify-full"}

_IDENTIFIER_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def _secret(name: str, default: str | None = None) -> str | None:
    """Return a setting from the environment, falling back to st.secrets."""
    value = os.getenv(name)
    if value not in (None, ""):
        return value
    try:  # st.secrets raises if no secrets file exists; streamlit may be absent in tests
        import streamlit as st

        if name in st.secrets:
            return str(st.secrets[name])
    except Exception:  # noqa: BLE001 - any failure simply means "not configured"
        pass
    return default


def normalize_database_url(url: str) -> tuple[str, dict[str, Any]]:
    """Convert a PostgreSQL URL into an SQLAlchemy pg8000 URL plus connect args.

    Accepts ``postgres://``, ``postgresql://`` and ``postgresql+<driver>://``
    URLs. ``sslmode=require`` (and stricter) is translated into an SSL context.
    """
    parsed = make_url(url)
    if not parsed.drivername.startswith(("postgresql", "postgres")):
        raise ValueError("Only PostgreSQL connection strings are supported.")

    query = dict(parsed.query)
    connect_args: dict[str, Any] = {}
    sslmode = str(query.get("sslmode", "")).lower()
    if sslmode in _SSL_REQUIRED_MODES:
        context = ssl.create_default_context()
        if sslmode == "require":  # libpq's "require" encrypts but does not verify
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        connect_args["ssl_context"] = context
    for key in list(query):
        if key in _LIBPQ_ONLY_OPTIONS:
            query.pop(key)

    parsed = parsed.set(drivername="postgresql+pg8000", query=query)
    return parsed.render_as_string(hide_password=False), connect_args


def mask_database_url(url: str | None) -> str:
    """Render a connection string with the password hidden, for display."""
    if not url:
        return "not configured"
    try:
        return make_url(url).render_as_string(hide_password=True)
    except Exception:  # noqa: BLE001
        return "invalid connection string"


@dataclass(frozen=True)
class Settings:
    database_url: str | None
    readonly_database_url: str | None
    openai_api_key: str | None
    openai_model: str
    openai_base_url: str | None
    data_schema: str
    meta_schema: str
    query_timeout_seconds: int
    max_result_rows: int
    max_upload_mb: int
    share_sample_values: bool
    max_repair_attempts: int
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def has_database(self) -> bool:
        return bool(self.database_url)

    @property
    def has_openai_key(self) -> bool:
        return bool(self.openai_api_key)

    @property
    def uses_readonly_role(self) -> bool:
        return bool(self.readonly_database_url)


def _int(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = _secret(name)
    try:
        value = int(raw) if raw is not None else default
    except ValueError:
        value = default
    return max(minimum, min(maximum, value))


def _bool(name: str, default: bool) -> bool:
    raw = _secret(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _schema_name(name: str, default: str) -> str:
    value = (_secret(name, default) or default).lower()
    if not _IDENTIFIER_RE.match(value):
        raise ValueError(f"{name} must be a simple lowercase identifier, got {value!r}")
    return value


def load_settings() -> Settings:
    """Read settings fresh from the environment / secrets."""
    data_schema = _schema_name("DATA_SCHEMA", "user_data")
    meta_schema = _schema_name("META_SCHEMA", "app_meta")
    if data_schema == meta_schema:
        raise ValueError("DATA_SCHEMA and META_SCHEMA must be different schemas.")
    return Settings(
        database_url=_secret("DATABASE_URL"),
        readonly_database_url=_secret("READONLY_DATABASE_URL"),
        openai_api_key=_secret("OPENAI_API_KEY"),
        openai_model=_secret("OPENAI_MODEL", "gpt-4o-mini") or "gpt-4o-mini",
        openai_base_url=_secret("OPENAI_BASE_URL"),
        data_schema=data_schema,
        meta_schema=meta_schema,
        query_timeout_seconds=_int("QUERY_TIMEOUT_SECONDS", 15, 1, 300),
        max_result_rows=_int("MAX_RESULT_ROWS", 1000, 10, 50_000),
        max_upload_mb=_int("MAX_UPLOAD_MB", 50, 1, 500),
        share_sample_values=_bool("SHARE_SAMPLE_VALUES", True),
        max_repair_attempts=_int("MAX_REPAIR_ATTEMPTS", 2, 0, 5),
    )
