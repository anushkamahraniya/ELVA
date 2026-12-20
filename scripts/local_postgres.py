"""Start a local PostgreSQL server without installing PostgreSQL system-wide."""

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
