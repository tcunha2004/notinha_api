"""Applies the numbered SQL files in db/migrations/ that a database doesn't have yet.

    PYTHONPATH=src uv run python -m api.migrate          # uses DATABASE_URL (env or .env)

Each pending file runs in its own transaction, in order, and is recorded in `schema_version`
in that same transaction: a failure rolls the file back and stops the run.
"""

import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv

MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"
BASELINE = "0001_baseline"
LOCK_ID = 7_351_105  # advisory lock: the API, the Lambda and a human may deploy at once


def migrate(url: str, directory: Path = MIGRATIONS) -> list[str]:
    """Applies the pending migrations and returns their versions (file names without .sql)."""
    applied_now = []
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))
        with conn.transaction():
            # A database built from the old schema.sql has tables but no version table: it is at the
            # baseline. The migrations up to 0005 are idempotent, so hand-run upgrade scripts are harmless
            # (0006 is not: it moves data around, and no database ever had it applied by hand).
            legacy = conn.execute(
                "SELECT to_regclass('schema_version') IS NULL AND to_regclass('users') IS NOT NULL"
            ).fetchone()[0]  # type: ignore
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_version ("
                " version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
            )
            if legacy:
                conn.execute(
                    "INSERT INTO schema_version (version) VALUES (%s)", (BASELINE,)
                )
        done = {r[0] for r in conn.execute("SELECT version FROM schema_version")}
        for file in sorted(directory.glob("*.sql")):
            if file.stem in done:
                continue
            with conn.transaction():
                conn.execute(file.read_text(encoding="utf-8"))  # type: ignore
                conn.execute(
                    "INSERT INTO schema_version (version) VALUES (%s)", (file.stem,)
                )
            applied_now.append(file.stem)
    return applied_now


if __name__ == "__main__":
    load_dotenv()
    url = os.getenv(
        "DATABASE_URL", "postgresql://notinha:notinha@localhost:5432/notinha"
    )
    applied = migrate(url)
    for version in applied:
        print(f"applied {version}")
    print(f"{len(applied)} migration(s) applied" if applied else "up to date")
