"""Daily Lista Inteligente run for every user: `PYTHONPATH=src uv run python -m workflow.smart_list`."""

import logging
import sys
from datetime import UTC, date, datetime, timedelta

import psycopg

from api.config.config import DATABASE_URL
from workflow.smart_list.graph import Graph

log = logging.getLogger(__name__)


def brasilia_today() -> date:
    # ponytail: fixed UTC-3 (Brazil has no DST since 2019); use ZoneInfo + tzdata if that changes.
    return (datetime.now(UTC) - timedelta(hours=3)).date()


def user_ids() -> list[str]:
    """Users with purchases, plus those with a list: it must be emptied if they deleted everything."""
    with psycopg.connect(DATABASE_URL) as conn:
        rows = conn.execute(
            "SELECT user_id::text FROM purchases UNION SELECT user_id::text FROM smart_list_items"
        )
        return [u for (u,) in rows]


def run_all(today: date | None = None) -> int:
    """Rewrites every user's list. Returns how many failed."""
    today = today or brasilia_today()
    graph = Graph()
    failed = 0
    for user_id in user_ids():
        try:
            graph.compiler.invoke({"user_id": user_id, "today": today})
        except Exception:
            log.exception("Smart list failed for %s", user_id)
            failed += 1
    return failed


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sys.exit(1 if run_all() else 0)
