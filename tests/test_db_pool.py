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
    for _ in range(3):  # sequential use reuses the same pooled connection
        with db.connect() as conn:
            assert conn.execute("SELECT 1").fetchone() == (1,)
            assert not conn.autocommit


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
