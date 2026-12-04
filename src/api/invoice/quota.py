"""Daily upload quota in Redis: one counter per user and Brasília day, so every receipt read
(each one an LLM call) is capped. The date is in the key: at midnight a fresh, empty key takes over,
and the old one expires by itself."""

from datetime import date

import redis

from workflow.smart_list.run import brasilia_today

DAILY_LIMIT = 5
QUOTA_TTL = 2 * 86400  # seconds: outlives its day, whatever the hour it was created


def key(user_id: str, day: date) -> str:
    return f"upload_quota:{user_id}:{day.isoformat()}"


def take(r: redis.Redis, user_id: str) -> str | None:
    """Takes one of today's slots. Returns its key (to give it back), None when none is left.
    INCR is atomic: two uploads at once never read the same count."""
    k = key(user_id, brasilia_today())
    pipe = r.pipeline()
    pipe.incr(k)
    pipe.expire(k, QUOTA_TTL)
    count, _ = pipe.execute()
    if count > DAILY_LIMIT:
        r.decr(k)  # the refused try doesn't count
        return None
    return k


def give_back(r: redis.Redis, k: str) -> None:
    """Returns a slot (the read failed on our side). Keyed by the day it was taken, even past midnight."""
    r.decr(k)
