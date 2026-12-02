"""The Postgres pool shared by the API and the Lambda: one pool per process, opened on first use."""

import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row, tuple_row
from psycopg_pool import ConnectionPool

load_dotenv()

DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql://notinha:notinha@localhost:5432/notinha"
)
POOL_MAX_SIZE = int(os.getenv("DB_POOL_MAX_SIZE", "10"))
POOL_TIMEOUT = 10  # seconds a request waits for a connection

_pool: ConnectionPool | None = None
_lock = threading.Lock()


def get_pool() -> ConnectionPool:
    global _pool
    with _lock:
        if _pool is None:
            _pool = ConnectionPool(
                DATABASE_URL,
                min_size=1,
                max_size=POOL_MAX_SIZE,
                # Postgres down or the pool exhausted: fail with a 503 in seconds, not after the 30 s default.
                timeout=POOL_TIMEOUT,
                # A hosted Postgres (Supabase/Neon) is behind a transaction-mode pooler, which breaks
                # server-side prepared statements (psycopg prepares after 5 executions): turn them off.
                # A network that starts dropping packets silently (a failover, a NAT that forgot the connection)
                # leaves a query waiting ~15 min for TCP to give up: keepalives and a send timeout make it
                # fail in ~15 s instead (tested on Linux; macOS ignores tcp_user_timeout).
                kwargs={
                    "prepare_threshold": None,
                    "keepalives_idle": 30,
                    "keepalives_interval": 10,
                    "keepalives_count": 3,
                    "tcp_user_timeout": 15_000,
                },
                # A connection idle for long (or frozen with a Lambda container) may have been closed
                # by the server or the pooler: test it on checkout instead of failing a request.
                check=ConnectionPool.check_connection,
                open=False,
            )
            _pool.open()
        return _pool


def close_pool() -> None:
    global _pool
    with _lock:
        pool, _pool = _pool, None
    if pool:
        pool.close()


@contextmanager
def connect(
    *, dict_rows: bool = False, autocommit: bool = False
) -> Iterator[psycopg.Connection]:
    """Like `with psycopg.connect(...) as conn`: commits on success, rolls back on error (with
    autocommit each statement is already saved). The connection goes back to the pool afterwards.
    Row type and autocommit are set on every checkout, so one use never leaks into the next."""
    with get_pool().connection() as conn:
        conn.row_factory = dict_row if dict_rows else tuple_row  # type: ignore[assignment]
        conn.autocommit = autocommit
        yield conn
