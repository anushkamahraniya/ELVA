"""Shared pytest fixtures.

Database tests run against a **real PostgreSQL** server:

* ``TEST_DATABASE_URL`` if set (e.g. a Docker container in CI), otherwise
* a throw-away server started with ``pgserver`` (pip install -r requirements-dev.txt).

Tests use their own schemas (``test_user_data`` / ``test_app_meta``) which are
dropped before and after the session, so an existing app database is never touched.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

import pytest

# Must be set before config / models are imported.
os.environ["DATA_SCHEMA"] = "test_user_data"
os.environ["META_SCHEMA"] = "test_app_meta"
os.environ.setdefault("SHARE_SAMPLE_VALUES", "true")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text  # noqa: E402

from config import load_settings  # noqa: E402
from services.database_service import DatabaseService  # noqa: E402


def _database_url() -> str | None:
    url = os.getenv("TEST_DATABASE_URL")
    if url:
        return url
    try:
        import pgserver
    except ImportError:
        return None
    data_dir = Path(tempfile.gettempdir()) / "text2sql_pytest_pg"
    server = pgserver.get_server(data_dir, cleanup_mode=None)
    return server.get_uri()


@pytest.fixture(scope="session")
def database_url() -> str:
    url = _database_url()
    if not url:
        pytest.skip("No PostgreSQL available: set TEST_DATABASE_URL or install pgserver.")
    return url


@pytest.fixture(scope="session")
def settings(database_url):
    os.environ["DATABASE_URL"] = database_url
    os.environ.pop("READONLY_DATABASE_URL", None)
    return load_settings()


def _drop_schemas(db: DatabaseService) -> None:
    with db.engine.begin() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {db.quote(db.data_schema)} CASCADE"))
        conn.execute(text(f"DROP SCHEMA IF EXISTS {db.quote(db.meta_schema)} CASCADE"))


@pytest.fixture(scope="session")
def session_db(settings) -> DatabaseService:
    db = DatabaseService(settings)
    ok, message = db.test_connection()
    if not ok:
        pytest.skip(message)
    _drop_schemas(db)
    db.initialize()
    yield db
    _drop_schemas(db)
    db.engine.dispose()


@pytest.fixture()
def db(session_db) -> DatabaseService:
    """A clean database for each test (schemas emptied, metadata tables recreated)."""
    _drop_schemas(session_db)
    session_db.initialize()
    return session_db


@pytest.fixture()
def sample_db(db) -> DatabaseService:
    """Database pre-loaded with the demo retail datasets through the real upload pipeline."""
    from services.sample_data_service import load_sample_datasets, sample_files_available

    if not sample_files_available():
        from scripts.generate_sample_data import generate

        generate()
    load_sample_datasets(db)
    return db


class FakeLLM:
    """Scripted stand-in for the OpenAI client. Records every prompt it receives."""

    model = "fake-model"

    def __init__(self, responses: list[dict[str, Any] | Exception] | Callable[[str, str], dict[str, Any]]):
        self.responses = responses
        self.calls: list[dict[str, str]] = []

    def complete_json(self, system: str, user: str, schema_name: str, schema: dict[str, Any]) -> dict[str, Any]:
        self.calls.append({"system": system, "user": user, "schema_name": schema_name})
        if callable(self.responses):
            return self.responses(system, user)
        response = self.responses[min(len(self.calls), len(self.responses)) - 1]
        if isinstance(response, Exception):
            raise response
        return response


def sql_reply(sql: str, *, can_answer: bool = True, chart_type: str = "table", tables: list[str] | None = None,
              explanation: str = "Test explanation.") -> dict[str, Any]:
    return {"can_answer": can_answer, "sql": sql, "explanation": explanation, "tables_used": tables or [],
            "assumptions": "", "chart_type": chart_type}


@pytest.fixture()
def fake_llm_factory():
    return FakeLLM
