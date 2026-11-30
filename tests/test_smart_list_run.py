from datetime import date

from workflow.smart_list import __main__ as runner


class FakeGraph:
    def __init__(self):
        self.compiler = self
        self.seen = []

    def invoke(self, state):
        self.seen.append(state)
        if state["user_id"] == "bad":
            raise RuntimeError("boom")


def test_one_user_failing_does_not_stop_the_others(monkeypatch):
    graph = FakeGraph()
    monkeypatch.setattr(runner, "Graph", lambda: graph)
    monkeypatch.setattr(runner, "user_ids", lambda: ["a", "bad", "b"])
    assert runner.run_all(date(2026, 11, 30)) == 1
    assert [s["user_id"] for s in graph.seen] == ["a", "bad", "b"]
    assert graph.seen[0]["today"] == date(2026, 11, 30)
