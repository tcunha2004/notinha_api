"""Daily upload quota in Redis: one counter per user and Brasília day."""

from datetime import date

import fakeredis
import pytest

from api.invoice import quota


@pytest.fixture
def r():
    return fakeredis.FakeRedis(decode_responses=True)


def test_takes_up_to_the_limit_then_refuses(r):
    for _ in range(quota.DAILY_LIMIT):
        assert quota.take(r, "user-1") is not None
    assert quota.take(r, "user-1") is None
    # the refused try isn't counted
    assert r.get(quota.key("user-1", quota.brasilia_today())) == str(quota.DAILY_LIMIT)


def test_counter_expires_by_itself(r):
    k = quota.take(r, "user-1")
    assert 0 < r.ttl(k) <= quota.QUOTA_TTL


def test_give_back_frees_a_slot(r):
    keys = [quota.take(r, "user-1") for _ in range(quota.DAILY_LIMIT)]
    quota.give_back(r, keys[0])
    assert quota.take(r, "user-1") is not None
    assert quota.take(r, "user-1") is None


def test_users_and_days_are_separate(r, monkeypatch):
    for _ in range(quota.DAILY_LIMIT):
        quota.take(r, "user-1")
    assert quota.take(r, "user-2") is not None
    monkeypatch.setattr(quota, "brasilia_today", lambda: date(2099, 1, 1))
    assert quota.take(r, "user-1") is not None
