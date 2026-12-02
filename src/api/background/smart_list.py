"""Rewrites a user's Lista Inteligente right after a receipt, so the list doesn't wait for the daily run.
Runs after the upload job is done; a failure only logs (the next receipt or the daily run tries again).
While it runs, a Redis flag tells the app the list is being generated (GET /smart_list `refreshing`)."""

import logging

import redis

from workflow.smart_list.graph import Graph
from workflow.smart_list.run import brasilia_today

log = logging.getLogger(__name__)

# The flag expires by itself if the process dies mid-refresh.
REFRESHING_TTL = 600  # seconds


def refreshing_key(user_id: str) -> str:
    return f"smart_list_refreshing:{user_id}"


def is_refreshing(r: redis.Redis, user_id: str) -> bool:
    return bool(r.exists(refreshing_key(user_id)))


def mark_refreshing(r: redis.Redis, user_id: str) -> None:
    r.set(refreshing_key(user_id), 1, ex=REFRESHING_TTL)


def refresh_smart_list(user_id: str, r: redis.Redis) -> None:
    # ponytail: one flag per user, not a counter: with two refreshes overlapping, the first to finish
    # clears it early. Harmless (the card just stops saying "being generated" a bit sooner).
    try:
        mark_refreshing(r, user_id)
        Graph().compiler.invoke({"user_id": user_id, "today": brasilia_today()})
    except Exception:
        log.exception("Smart list refresh failed for %s", user_id)
    finally:
        try:
            r.delete(refreshing_key(user_id))
        except redis.RedisError:
            log.exception("Could not clear the refreshing flag of %s", user_id)
