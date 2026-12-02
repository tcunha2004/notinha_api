import os
import uuid

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

# The tests never use the dev database: they run against their own, which they create and migrate.
# Config reads DATABASE_URL at import time, and load_dotenv() would otherwise pick up the real .env
# (it walks up directories, even from a worktree), so set everything before importing the app.
TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL", "postgresql://notinha:notinha@localhost:5432/notinha_test"
)
if conninfo_to_dict(TEST_DATABASE_URL)["dbname"] == "notinha":
    pytest.exit(
        "TEST_DATABASE_URL points at the dev database 'notinha': the tests wipe their database.",
        returncode=2,
    )
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
# Plain assignment for the client ID: a real value from .env would break the audience assert.
os.environ["GOOGLE_CLIENT_ID"] = "test-client-id"
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("S3_BUCKET_NAME", "test-bucket")
# Plain assignment: the suite must not depend on the developer's .env (the code default is "true").
os.environ["COOKIE_SECURE"] = "false"

import fakeredis
from fastapi.testclient import TestClient

from api.auth.auth import get_redis
from api.main import api
from api.migrate import migrate
from common import db


@pytest.fixture(autouse=True)
def users_db(monkeypatch):
    """In-memory users table, so the API tests don't need Postgres.
    The real SQL is covered in test_save_node.py."""
    users: dict[str, dict] = {}

    def upsert(claims):
        user_id = f"user-{claims['sub']}"
        users[user_id] = {k: claims.get(k, "") for k in ("email", "name", "picture")}
        return user_id

    monkeypatch.setattr("api.auth.auth.upsert_user", upsert)
    monkeypatch.setattr("api.auth.auth.load_user", users.get)
    return users


@pytest.fixture
def redis_client():
    return fakeredis.FakeRedis(decode_responses=True)


@pytest.fixture
def client(redis_client):
    api.dependency_overrides[get_redis] = lambda: redis_client
    yield TestClient(api)
    api.dependency_overrides.clear()


@pytest.fixture
def google_claims(monkeypatch):
    claims = {
        "sub": "google-123",
        "email": "ana@example.com",
        "email_verified": True,
        "name": "Ana Souza",
        "picture": "https://example.com/ana.png",
    }

    def fake_verify(token, request, audience):
        if token != "valid-token":
            raise ValueError("bad token")
        assert audience == "test-client-id"
        return claims

    monkeypatch.setattr("api.auth.auth.id_token.verify_oauth2_token", fake_verify)
    return claims


def _url(dbname: str) -> str:
    return make_conninfo(TEST_DATABASE_URL, dbname=dbname)


@pytest.fixture(scope="session")
def db_server():
    """Creates the test database if missing and migrates it with the real migration runner.
    FAILS (never skips) when Postgres is unreachable: a skipped SQL test looks like a green run."""
    error = None
    try:
        with psycopg.connect(_url("postgres"), autocommit=True, connect_timeout=3) as c:
            name = conninfo_to_dict(TEST_DATABASE_URL)["dbname"]
            if not c.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (name,)
            ).fetchone():
                c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    except psycopg.OperationalError as e:
        error = str(e).splitlines()[0]
    if error:
        pytest.fail(
            f"Postgres is not reachable for the tests ({error}).\n"
            "Start it from the parent folder with `docker compose up -d postgres`, "
            "or point TEST_DATABASE_URL at another Postgres server.",
            pytrace=False,
        )
    migrate(TEST_DATABASE_URL)


def _truncate_all():
    with psycopg.connect(TEST_DATABASE_URL) as conn:
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT tablename FROM pg_tables"
                " WHERE schemaname = 'public' AND tablename <> 'schema_version'"
            )
        ]
        conn.execute(
            sql.SQL("TRUNCATE {} RESTART IDENTITY CASCADE").format(
                sql.SQL(", ").join(map(sql.Identifier, tables))
            )
        )


@pytest.fixture
def test_db(db_server):
    """Empty migrated test database for one test; leaves no data behind.
    DB test modules use it with `pytestmark = pytest.mark.usefixtures("test_db")`."""
    _truncate_all()
    yield TEST_DATABASE_URL
    _truncate_all()
    if db._pool:  # a test that leaked a pooled connection fails here, not a later test
        db._pool.wait()  # connections still being opened count in pool_size but aren't available yet
        stats = db._pool.get_stats()
        assert stats["pool_available"] == stats["pool_size"], "pooled connection leaked"


@pytest.fixture
def scratch_db(db_server):
    """Factory of empty throwaway databases (dropped afterwards), for tests of the migrations themselves."""
    base = conninfo_to_dict(TEST_DATABASE_URL)["dbname"]
    names: list[str] = []

    def make() -> str:
        names.append(f"{base}_{uuid.uuid4().hex[:8]}")
        with psycopg.connect(_url("postgres"), autocommit=True) as c:
            c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(names[-1])))
        return _url(names[-1])

    yield make
    with psycopg.connect(_url("postgres"), autocommit=True) as c:
        for n in names:
            c.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(n))
            )
