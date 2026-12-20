"""Start a local PostgreSQL server without installing PostgreSQL system-wide.

Uses the ``pgserver`` package (pip install -r requirements-dev.txt), which ships
real PostgreSQL binaries. Data is kept in ``.pgdata/`` next to the project.
Prints a DATABASE_URL to put in your .env. The server keeps running in the
background until you stop it (``--stop``) or reboot.

    python scripts/local_postgres.py
    python scripts/local_postgres.py --stop

Alternatives: ``docker compose up -d`` (see docker-compose.yml) or a free hosted
database such as Neon or Supabase.
"""

from __future__ import annotations

import argparse
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / ".pgdata"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stop", action="store_true", help="Stop the local server")
    args = parser.parse_args()
    try:
        import pgserver
    except ImportError as error:
        raise SystemExit("pgserver is not installed: pip install -r requirements-dev.txt") from error

    server = pgserver.get_server(DATA_DIR, cleanup_mode=None)
    if args.stop:
        server.cleanup()
        print("Local PostgreSQL stopped.")
        return
    print("Local PostgreSQL is running.")
    print(f"DATABASE_URL={server.get_uri()}")


if __name__ == "__main__":
    main()
