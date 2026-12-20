"""Initialise the PostgreSQL database for the platform.

* creates the data schema (uploaded tables) and the metadata schema
* creates the metadata tables (datasets, columns, relationships, query history)
* optionally creates a **read-only role** for query execution and prints the
  READONLY_DATABASE_URL to put in your .env
* optionally loads the demo datasets

    python scripts/init_db.py                       # schemas + metadata tables
    python scripts/init_db.py --readonly-user t2s_reader --readonly-password '...'
    python scripts/init_db.py --load-sample-data

Run it with an admin/owner connection in DATABASE_URL.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from config import load_settings  # noqa: E402
from services.database_service import DatabaseService  # noqa: E402
from services.sample_data_service import load_sample_datasets  # noqa: E402
from utils.validators import is_valid_identifier  # noqa: E402


def _literal(value: str) -> str:
    """Quote a string literal for DDL statements that cannot use bind parameters."""
    return "'" + value.replace("'", "''") + "'"


def create_readonly_role(db: DatabaseService, user: str, password: str) -> str:
    if not is_valid_identifier(user):
        raise SystemExit(f"Invalid role name {user!r}: use lowercase letters, digits and underscores.")
    quote = db.quote
    data, meta = quote(db.data_schema), quote(db.meta_schema)
    role = quote(user)
    with db.engine.begin() as conn:
        exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": user}).first()
        verb = "ALTER" if exists else "CREATE"
        conn.execute(text(f"{verb} ROLE {role} WITH LOGIN PASSWORD {_literal(password)} "
                          "NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT"))
        database = conn.execute(text("SELECT current_database()")).scalar()
        owner = conn.execute(text("SELECT current_user")).scalar()
        statements = [
            f"GRANT CONNECT ON DATABASE {quote(database)} TO {role}",
            f"GRANT USAGE ON SCHEMA {data} TO {role}",
            f"GRANT SELECT ON ALL TABLES IN SCHEMA {data} TO {role}",
            # Tables created later by the app (owner role) become readable automatically.
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {quote(owner)} IN SCHEMA {data} GRANT SELECT ON TABLES TO {role}",
            f"REVOKE ALL ON SCHEMA {meta} FROM {role}",
            f"REVOKE CREATE ON SCHEMA public FROM PUBLIC",
            f"ALTER ROLE {role} SET default_transaction_read_only = on",
            f"ALTER ROLE {role} SET statement_timeout = '30s'",
        ]
        for statement in statements:
            conn.execute(text(statement))

    url = make_url(db.settings.database_url).set(username=user, password=password)
    return url.render_as_string(hide_password=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--readonly-user", help="Name of the read-only role to create/update")
    parser.add_argument("--readonly-password", help="Password for the read-only role")
    parser.add_argument("--load-sample-data", action="store_true", help="Load the demo retail datasets")
    args = parser.parse_args()

    settings = load_settings()
    db = DatabaseService(settings)
    ok, message = db.test_connection()
    print(message)
    if not ok:
        raise SystemExit(1)

    db.initialize()
    print(f"Schemas '{settings.data_schema}' and '{settings.meta_schema}' and metadata tables are ready.")

    if args.readonly_user:
        if not args.readonly_password:
            raise SystemExit("--readonly-password is required with --readonly-user")
        url = create_readonly_role(db, args.readonly_user, args.readonly_password)
        print(f"Read-only role '{args.readonly_user}' is ready. Add this to your .env / secrets:")
        print(f"READONLY_DATABASE_URL={url}")

    if args.load_sample_data:
        for table, rows in load_sample_datasets(db).items():
            print(f"  loaded {table}: {rows} rows")
        print("Relationships detected:")
        for relationship in db.list_relationships():
            print(f"  {relationship['from_table']}.{relationship['from_column']} -> "
                  f"{relationship['to_table']}.{relationship['to_column']} ({relationship['confidence']:.0%})")


if __name__ == "__main__":
    main()
