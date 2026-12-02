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
        if upgrades_applied:
            # The upgrade scripts that existed (up to 0005) ran by hand. 0006 moves data around and
            # is not re-runnable: a real database never had it applied by hand.
            for name in ALL[: ALL.index("0006_per_user_catalog")]:
                conn.execute((MIGRATIONS / f"{name}.sql").read_text(encoding="utf-8"))
        else:  # only the baseline
            conn.execute((MIGRATIONS / f"{ALL[0]}.sql").read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO users (google_sub, email, name, picture) VALUES ('g', 'e', 'n', 'p')"
        )

    applied = migrate(url)

    # The baseline is adopted, not run. Hand-run upgrades are harmless to run again (they are idempotent).
    assert applied == ALL[1:]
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


def test_per_user_catalog_splits_the_shared_rows_without_losing_data(
    scratch_db, tmp_path
):
    """0006 on a database at 0005 with stores, products and gtins shared by two users."""
    url = scratch_db()
    for f in MIGRATIONS.glob("*.sql"):
        if f.stem <= "0005_purchases_unique_receipt":
            (tmp_path / f.name).write_text(f.read_text(encoding="utf-8"))
    migrate(url, tmp_path)

    def one(conn, sql, *args):
        return conn.execute(sql, args).fetchone()[0]

    with psycopg.connect(url) as conn:
        ana, bia, _idle = (
            one(
                conn,
                "INSERT INTO users (google_sub, email, name, picture) VALUES (%s, 'e', 'n', 'p') RETURNING id",
                sub,
            )
            for sub in ("a", "b", "c")
        )
        shared, only_ana, orphan = (
            one(
                conn,
                "INSERT INTO stores (cnpj, name, address, logo) VALUES (%s, %s, 'Rua A', %s) RETURNING id",
                cnpj,
                name,
                logo,
            )
            for cnpj, name, logo in (
                ("11", "Mercado", "https://x/logo.png"),
                ("22", "Padaria", None),
                ("33", "Sem compras", None),
            )
        )
        brand = one(
            conn,
            "INSERT INTO brands (name, key) VALUES ('Pilão', 'pilao') RETURNING id",
        )
        cafe, arroz, _unused, only_cached = (
            one(
                conn,
                "INSERT INTO products (name, brand_id, package_size, package_unit) VALUES (%s, %s, %s, %s) RETURNING id",
                *args,
            )
            for args in (
                ("Café", brand, 500, "g"),
                ("Arroz", None, None, None),
                ("Nunca usado", None, None, None),
                ("Só no cache", None, 1, "un"),
            )
        )
        conn.execute(
            "INSERT INTO gtins (gtin, product_id, category) VALUES ('00007896061900167', %s, 'MATINAIS'), ('00000000000000', %s, NULL)",
            (cafe, only_cached),
        )

        def purchase(user, store, at):
            return one(
                conn,
                "INSERT INTO purchases (user_id, store_id, purchased_at, s3_object_key, status)"
                " VALUES (%s, %s, %s, 'k', 'ok') RETURNING id",
                user,
                store,
                at,
            )

        items = {  # purchase -> products of its lines
            purchase(ana, shared, "2025-03-15 10:00"): [cafe, arroz],
            purchase(ana, shared, "2025-03-16 10:00"): [cafe, None],
            purchase(ana, only_ana, "2025-03-17 10:00"): [arroz],
            purchase(bia, shared, "2025-03-15 10:00"): [cafe],  # same time: other user
            purchase(bia, None, None): [arroz],
        }
        for purchase_id, products in items.items():
            for product in products:
                conn.execute(
                    "INSERT INTO purchase_items (purchase_id, product_id) VALUES (%s, %s)",
                    (purchase_id, product),
                )
        for user, prices in (
            (ana, {str(shared): 10, str(only_ana): 5, str(orphan): 1}),
            (bia, {str(shared): 9}),
        ):
            conn.execute(
                "INSERT INTO smart_list_items (user_id, key, name, typical_quantity, typical_unit,"
                " interval_days, last_bought_at, urgency, prices)"
                " VALUES (%s, 'cafe', 'Café', 1, 'UN', 7, '2025-03-15', 1, %s)",
                (user, psycopg.types.json.Jsonb(prices)),
            )

    assert migrate(url) == ["0006_per_user_catalog"]

    with psycopg.connect(url) as conn:
        # Stores: one row per (user, cnpj); the one nobody bought from is gone.
        stores = conn.execute(
            "SELECT user_id, cnpj, name, address, logo FROM stores ORDER BY cnpj, user_id"
        ).fetchall()
        assert sorted(stores) == sorted(
            [
                (ana, "11", "Mercado", "Rua A", "https://x/logo.png"),
                (bia, "11", "Mercado", "Rua A", "https://x/logo.png"),
                (ana, "22", "Padaria", "Rua A", None),
            ]
        )
        # Every purchase kept its store (same CNPJ) and now points at its own user's row.
        assert conn.execute(
            """SELECT u.google_sub, s.cnpj, p.purchased_at::text FROM purchases p
               LEFT JOIN stores s ON s.id = p.store_id AND s.user_id = p.user_id
               JOIN users u ON u.id = p.user_id ORDER BY 1, 3"""
        ).fetchall() == [
            ("a", "11", "2025-03-15 10:00:00"),
            ("a", "11", "2025-03-16 10:00:00"),
            ("a", "22", "2025-03-17 10:00:00"),
            ("b", "11", "2025-03-15 10:00:00"),
            ("b", None, None),
        ]
        assert conn.execute(
            "SELECT count(*) FROM purchases WHERE store_id IS NULL"
        ).fetchone() == (1,)

        # Products: a copy per user that used it; unused ones are gone; items keep their product.
        assert conn.execute("SELECT count(*) FROM products").fetchone() == (4,)
        assert sorted(
            conn.execute(
                """SELECT u.google_sub, pr.name, count(*) FROM purchase_items i
                   JOIN purchases p ON p.id = i.purchase_id
                   LEFT JOIN products pr ON pr.id = i.product_id AND pr.user_id = p.user_id
                   JOIN users u ON u.id = p.user_id GROUP BY 1, 2""",
            ).fetchall(),
            key=str,
        ) == sorted(
            [
                ("a", "Café", 2),
                ("a", "Arroz", 2),
                ("a", None, 1),
                ("b", "Café", 1),
                ("b", "Arroz", 1),
            ],
            key=str,
        )
        assert conn.execute(
            "SELECT name, brand_id, package_size::int, package_unit FROM products WHERE name = 'Café' AND user_id = %s",
            (bia,),
        ).fetchone() == ("Café", brand, 500, "g")
        assert conn.execute(
            "SELECT count(*) FROM products WHERE name IN ('Nunca usado', 'Só no cache')"
        ).fetchone() == (0,)

        # gtins hold the product's values, no longer a reference to anyone's row.
        assert conn.execute(
            """SELECT gtin, name, brand, package_size::int, package_unit, category::text
               FROM gtins ORDER BY gtin"""
        ).fetchall() == [
            ("00000000000000", "Só no cache", None, 1, "un", None),
            ("00007896061900167", "Café", "Pilão", 500, "g", "MATINAIS"),
        ]
        assert conn.execute(
            "SELECT count(*) FROM information_schema.columns WHERE table_name = 'gtins' AND column_name = 'product_id'"
        ).fetchone() == (0,)

        # smart_list prices follow each user's own store ids; the unknown one is dropped.
        for user, expected in (
            (ana, {"11": 10, "22": 5}),
            (bia, {"11": 9}),
        ):
            [prices] = conn.execute(
                "SELECT prices FROM smart_list_items WHERE user_id = %s", (user,)
            ).fetchone()
            own = dict(
                conn.execute(
                    "SELECT id::text, cnpj FROM stores WHERE user_id = %s", (user,)
                ).fetchall()
            )
            assert {own[k]: v for k, v in prices.items()} == expected

        # The receipt index and the new identity rules hold.
        assert conn.execute(
            "SELECT count(*) FROM pg_indexes WHERE indexname = 'purchases_receipt_idx'"
        ).fetchone() == (1,)
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute("INSERT INTO stores (user_id, cnpj) VALUES (%s, '11')", (ana,))
    assert migrate(url) == []
