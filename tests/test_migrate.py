"""The migration runner and db/schema.sql, against throwaway databases."""

from pathlib import Path

import psycopg
import pytest

from api.migrate import MIGRATIONS, migrate

DB = Path(__file__).resolve().parents[1] / "db"
ALL = [f.stem for f in sorted(MIGRATIONS.glob("*.sql"))]


def run(url, sql):
    with psycopg.connect(url) as conn:
        return (
            conn.execute(sql).fetchall()
            if sql.lstrip().startswith("SELECT")
            else conn.execute(sql)
        )


def versions(url):
    return [
        r[0] for r in run(url, "SELECT version FROM schema_version ORDER BY version")
    ]


def structure(url):
    """Everything schema.sql and the migrations must agree on (column order aside)."""
    queries = [
        """SELECT c.relname, c.relkind, a.attname, format_type(a.atttypid, a.atttypmod),
                  a.attnotnull, a.attidentity, a.attgenerated, pg_get_expr(d.adbin, d.adrelid)
             FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
             LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
            WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'v', 'm', 'p')
              AND a.attnum > 0 AND NOT a.attisdropped ORDER BY 1, 3""",
        """SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid)
             FROM pg_constraint WHERE connamespace = 'public'::regnamespace ORDER BY 1, 2""",
        "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' ORDER BY 1",
        """SELECT t.typname, array_agg(e.enumlabel ORDER BY e.enumsortorder)
             FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid GROUP BY 1 ORDER BY 1""",
        "SELECT version FROM schema_version ORDER BY 1",
    ]
    return [run(url, q) for q in queries]


def test_fresh_database_gets_every_migration(scratch_db):
    url = scratch_db()
    assert migrate(url) == ALL
    assert versions(url) == ALL
    assert run(url, "SELECT count(*) FROM smart_list_names") == [(0,)]


def test_second_run_applies_nothing(scratch_db):
    url = scratch_db()
    migrate(url)
    assert migrate(url) == []


def test_schema_sql_equals_baseline_plus_migrations(scratch_db):
    """The compose Postgres builds a new database from schema.sql alone: it must not drift."""
    from_schema, from_migrations = scratch_db(), scratch_db()
    with psycopg.connect(from_schema) as conn:
        conn.execute((DB / "schema.sql").read_text(encoding="utf-8"))
    migrate(from_migrations)
    assert structure(from_schema) == structure(from_migrations)
    assert migrate(from_schema) == []  # schema.sql marks every migration as applied


@pytest.mark.parametrize("upgrades_applied", [False, True])
def test_existing_database_without_version_table_is_adopted_keeping_its_data(
    scratch_db, upgrades_applied
):
    """The dev database: built from schema.sql + hand-run upgrade scripts, no schema_version."""
    url = scratch_db()
    with psycopg.connect(url) as conn:
        if upgrades_applied:  # all the upgrade scripts ran by hand
            conn.execute((DB / "schema.sql").read_text(encoding="utf-8"))
            conn.execute("DROP TABLE schema_version")
        else:  # only the baseline
            conn.execute((MIGRATIONS / f"{ALL[0]}.sql").read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO users (google_sub, email, name, picture) VALUES ('g', 'e', 'n', 'p')"
        )

    applied = migrate(url)

    assert applied == ALL[1:]  # the baseline is adopted, not run
    assert versions(url) == ALL
    assert run(url, "SELECT google_sub FROM users") == [("g",)]
    reference = scratch_db()
    migrate(reference)
    assert structure(url) == structure(reference)


def test_failed_migration_rolls_back_and_is_not_recorded(scratch_db, tmp_path):
    url = scratch_db()
    (tmp_path / "0001_ok.sql").write_text("CREATE TABLE a (x int);")
    (tmp_path / "0002_bad.sql").write_text("CREATE TABLE b (x int); SELECT 1 / 0;")

    with pytest.raises(psycopg.errors.DivisionByZero):
        migrate(url, tmp_path)

    assert versions(url) == ["0001_ok"]
    assert run(url, "SELECT to_regclass('a')::text, to_regclass('b')::text") == [
        ("a", None)
    ]

    (tmp_path / "0002_bad.sql").write_text("CREATE TABLE b (x int);")
    assert migrate(url, tmp_path) == ["0002_bad"]


def test_unique_receipt_index_refuses_to_run_over_existing_duplicates(
    scratch_db, tmp_path
):
    """It must not delete anyone's purchases: it stops with a message and the DB stays as it was."""
    url = scratch_db()
    before = "0004_smart_list_v2"
    for f in MIGRATIONS.glob("*.sql"):
        if f.stem <= before:
            (tmp_path / f.name).write_text(f.read_text(encoding="utf-8"))
    migrate(url, tmp_path)
    with psycopg.connect(url) as conn:
        user = conn.execute(
            "INSERT INTO users (google_sub, email, name, picture) VALUES ('g', 'e', 'n', 'p') RETURNING id"
        ).fetchone()[0]  # type: ignore
        store = conn.execute(
            "INSERT INTO stores (cnpj, name) VALUES ('1', 's') RETURNING id"
        ).fetchone()[0]  # type: ignore
        for _ in range(2):
            conn.execute(
                "INSERT INTO purchases (user_id, store_id, purchased_at, s3_object_key, status)"
                " VALUES (%s, %s, '2025-03-15 14:32', 'k', 'ok')",
                (user, store),
            )

    with pytest.raises(psycopg.errors.RaiseException, match="duplicate purchases"):
        migrate(url)

    assert versions(url)[-1] == before
    assert run(url, "SELECT count(*) FROM purchases") == [(2,)]
