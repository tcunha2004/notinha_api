from datetime import date

import fakeredis
import pytest

from api.background import smart_list as refresh


@pytest.fixture
def r():
    return fakeredis.FakeRedis(decode_responses=True)


class FakeGraph:
    def __init__(self, r=None):
        self.compiler = self
        self.seen = []
        self.flag_while_running = None
        self.r = r

    def invoke(self, state):
        self.seen.append(state)
        if self.r:
            self.flag_while_running = refresh.is_refreshing(self.r, state["user_id"])
        if state["user_id"] == "bad":
            raise RuntimeError("boom")


def patch(monkeypatch, r=None):
    graph = FakeGraph(r)
    monkeypatch.setattr(refresh, "Graph", lambda: graph)
    monkeypatch.setattr(refresh, "brasilia_today", lambda: date(2026, 12, 1))
    return graph


def test_runs_the_users_graph_for_today(monkeypatch, r):
    graph = patch(monkeypatch)
    refresh.refresh_smart_list("u1", r)
    assert graph.seen == [{"user_id": "u1", "today": date(2026, 12, 1)}]


def test_a_failure_only_logs(monkeypatch, caplog, r):
    patch(monkeypatch)
    assert refresh.refresh_smart_list("bad", r) is None
    assert "Smart list refresh failed for bad" in caplog.text


def test_the_user_is_refreshing_only_while_it_runs(monkeypatch, r):
    graph = patch(monkeypatch, r)
    assert not refresh.is_refreshing(r, "u1")
    refresh.refresh_smart_list("u1", r)
    assert graph.flag_while_running is True
    assert not refresh.is_refreshing(r, "u1")  # and nobody else was ever refreshing


def test_a_failed_refresh_stops_being_refreshing(monkeypatch, r):
    patch(monkeypatch, r)
    refresh.refresh_smart_list("bad", r)
    assert not refresh.is_refreshing(r, "bad")


def test_the_flag_expires_by_itself_if_the_process_dies(r):
    r.set(refresh.refreshing_key("u1"), 1, ex=refresh.REFRESHING_TTL)
    assert 0 < r.ttl(refresh.refreshing_key("u1")) <= refresh.REFRESHING_TTL
