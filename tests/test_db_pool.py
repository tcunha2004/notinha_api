import threading

import pytest

from common import db

pytestmark = pytest.mark.usefixtures("test_db")


def test_commits_on_success_and_rolls_back_on_error():
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO users (google_sub, email, name, picture) VALUES ('a', 'e', 'n', 'p')"
        )
    with pytest.raises(RuntimeError), db.connect() as conn:
        conn.execute(
            "INSERT INTO users (google_sub, email, name, picture) VALUES ('b', 'e', 'n', 'p')"
        )
        raise RuntimeError("boom")
    with db.connect() as conn:
        assert conn.execute("SELECT google_sub FROM users").fetchall() == [("a",)]


def test_dict_rows_and_autocommit_do_not_leak_to_the_next_checkout():
    with db.connect(dict_rows=True, autocommit=True) as conn:
        assert conn.execute("SELECT 1 AS one").fetchone() == {"one": 1}
        assert conn.autocommit
        dirty = conn.info.backend_pid
    for _ in range(
        db.POOL_MAX_SIZE + 1
    ):  # cycles through the pool until the dirty one is back
        with db.connect() as conn:
            assert conn.execute("SELECT 1").fetchone() == (1,)
            assert not conn.autocommit
            if conn.info.backend_pid == dirty:
                return
    pytest.fail("never got the connection used above back")


def test_autocommit_saves_each_statement_even_if_a_later_one_fails():
    with pytest.raises(RuntimeError), db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO users (google_sub, email, name, picture) VALUES ('c', 'e', 'n', 'p')"
        )
        raise RuntimeError("boom")
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM users").fetchone() == (1,)


def test_connections_are_reused_not_opened_per_call():
    pool = db.get_pool()
    pool.wait()  # the pool's own first connection is ready
    opened = pool.get_stats()["connections_num"]
    for _ in range(5):
        with db.connect():
            pass
    assert pool.get_stats()["connections_num"] == opened


def test_prepared_statements_are_off_for_transaction_mode_poolers():
    with db.connect() as conn:
        assert conn.prepare_threshold is None


def test_one_pool_is_shared_across_threads():
    pools = []
    t = [threading.Thread(target=lambda: pools.append(db.get_pool())) for _ in range(8)]
    [x.start() for x in t]
    [x.join() for x in t]
    assert len({id(p) for p in pools}) == 1


def test_the_api_closes_the_pool_on_shutdown():
    from fastapi.testclient import TestClient

    from api.main import api

    db.get_pool()
    with TestClient(api):
        pass  # starts and stops the app: runs its lifespan
    assert db._pool is None


def test_a_leaked_connection_is_visible_in_the_pool_stats():
    pool = db.get_pool()
    pool.wait()
    ctx = db.connect()
    ctx.__enter__()
    stats = pool.get_stats()
    assert stats["pool_available"] < stats["pool_size"]
    ctx.__exit__(None, None, None)


def test_pool_size_and_timeout_come_from_the_config():
    pool = db.get_pool()
    assert pool.max_size == db.POOL_MAX_SIZE
    assert pool.timeout == db.POOL_TIMEOUT


def test_database_down_fails_fast(monkeypatch):
    """Unreachable Postgres is a quick OperationalError (503), not a 30 s wait on each request."""
    import time

    import psycopg

    db.close_pool()
    monkeypatch.setattr(db, "DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none")
    monkeypatch.setattr(db, "POOL_TIMEOUT", 1)
    started = time.monotonic()
    with pytest.raises(psycopg.OperationalError), db.connect():
        pass
    assert time.monotonic() - started < 5
    db.close_pool()


def test_a_dead_network_fails_a_query_in_seconds():
    """Without these, a connection whose network drops packets silently waits ~15 min (checked on Linux)."""
    kwargs = db.get_pool().kwargs
    assert kwargs["tcp_user_timeout"] == 15_000
    assert kwargs["keepalives_idle"] == 30
    with (
        db.connect() as conn
    ):  # libpq accepts them here too (macOS has no TCP_USER_TIMEOUT)
        assert conn.execute("SELECT 1").fetchone() == (1,)
