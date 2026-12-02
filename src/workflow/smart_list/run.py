"""Daily Lista Inteligente run for every user (entry points: `__main__` and `lambda_handler`)."""

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta

from common.db import POOL_MAX_SIZE, connect
from workflow.smart_list.graph import Graph

log = logging.getLogger(__name__)

# Users in flight at once: the work is mostly waiting on the LLM. Each worker holds at most one
# pooled connection at a time, so run_all never asks for more workers than the pool has.
WORKERS = int(os.getenv("SMART_LIST_WORKERS", "5"))


def brasilia_today() -> date:
    # ponytail: fixed UTC-3 (Brazil has no DST since 2019); use ZoneInfo + tzdata if that changes.
    return (datetime.now(UTC) - timedelta(hours=3)).date()


def user_ids() -> list[str]:
    """Users with purchases, plus those with a list: it must be emptied if they deleted everything."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT user_id::text FROM purchases UNION SELECT user_id::text FROM smart_list_items"
        )
        return [u for (u,) in rows]


def run_all(today: date | None = None, workers: int | None = None) -> int:
    """Rewrites every user's list, a few at a time. Returns how many failed.
    One user's failure is logged and never stops the others."""
    today = today or brasilia_today()
    graph = (
        Graph()
    )  # compiled without a checkpointer: invoking it from several threads is safe

    def one(user_id: str) -> int:
        try:
            graph.compiler.invoke({"user_id": user_id, "today": today})
            return 0
        except Exception:
            log.exception("Smart list failed for %s", user_id)
            return 1

    with ThreadPoolExecutor(max(1, min(workers or WORKERS, POOL_MAX_SIZE))) as pool:
        return sum(pool.map(one, user_ids()))
