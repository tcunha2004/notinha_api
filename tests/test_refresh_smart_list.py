from datetime import date

from api.background import smart_list as refresh


class FakeGraph:
    def __init__(self):
        self.compiler = self
        self.seen = []

    def invoke(self, state):
        self.seen.append(state)
        if state["user_id"] == "bad":
            raise RuntimeError("boom")


def patch(monkeypatch):
    graph = FakeGraph()
    monkeypatch.setattr(refresh, "Graph", lambda: graph)
    monkeypatch.setattr(refresh, "brasilia_today", lambda: date(2026, 12, 1))
    return graph


def test_runs_the_users_graph_for_today(monkeypatch):
    graph = patch(monkeypatch)
    refresh.refresh_smart_list("u1")
    assert graph.seen == [{"user_id": "u1", "today": date(2026, 12, 1)}]


def test_a_failure_only_logs(monkeypatch, caplog):
    patch(monkeypatch)
    assert refresh.refresh_smart_list("bad") is None
    assert "Smart list refresh failed for bad" in caplog.text
