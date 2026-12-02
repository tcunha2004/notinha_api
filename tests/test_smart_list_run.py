import threading
import time
from datetime import date

from workflow.smart_list import run as runner


class FakeGraph:
    def __init__(self, delay=0.0):
        self.compiler = self
        self.seen = []
        self.delay = delay
        self.active = 0
        self.peak = 0
        self.lock = threading.Lock()

    def invoke(self, state):
        with self.lock:
            self.seen.append(state)
            self.active += 1
            self.peak = max(self.peak, self.active)
        time.sleep(self.delay)
        with self.lock:
            self.active -= 1
        if state["user_id"] == "bad":
            raise RuntimeError("boom")


def patch(monkeypatch, users, **kw):
    graph = FakeGraph(**kw)
    monkeypatch.setattr(runner, "Graph", lambda: graph)
    monkeypatch.setattr(runner, "user_ids", lambda: users)
    return graph


def test_one_user_failing_does_not_stop_the_others(monkeypatch):
    graph = patch(monkeypatch, ["a", "bad", "b"])
    assert runner.run_all(date(2026, 11, 30)) == 1
    assert sorted(s["user_id"] for s in graph.seen) == ["a", "b", "bad"]
    assert graph.seen[0]["today"] == date(2026, 11, 30)


def test_users_run_concurrently_but_bounded(monkeypatch):
    graph = patch(monkeypatch, [str(i) for i in range(12)], delay=0.05)
    assert runner.run_all(date(2026, 11, 30), workers=4) == 0
    assert len(graph.seen) == 12
    assert 1 < graph.peak <= 4


def test_every_failure_is_counted(monkeypatch):
    patch(monkeypatch, ["bad", "bad", "ok", "bad"])
    assert runner.run_all(date(2026, 11, 30), workers=3) == 3


def test_workers_never_exceed_the_db_pool(monkeypatch):
    graph = patch(monkeypatch, [str(i) for i in range(10)], delay=0.05)
    monkeypatch.setattr(runner, "POOL_MAX_SIZE", 2)
    runner.run_all(date(2026, 11, 30), workers=8)
    assert graph.peak <= 2


def test_the_compiled_graph_is_safe_to_share_between_threads(monkeypatch):
    """What run_all relies on: one compiled LangGraph (no checkpointer) invoked from many threads
    keeps each run's state apart."""
    from langgraph.graph import END, START, StateGraph
    from typing_extensions import TypedDict

    class S(TypedDict, total=False):
        user_id: str
        out: str

    def slow(state):
        time.sleep(0.02)
        return {"out": state["user_id"] * 2}

    builder = StateGraph(S)
    builder.add_node("n", slow)
    builder.add_edge(START, "n")
    builder.add_edge("n", END)
    compiled = builder.compile()
    results = {}

    def go(u):
        results[u] = compiled.invoke({"user_id": u})["out"]

    threads = [threading.Thread(target=go, args=(str(i),)) for i in range(20)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results == {str(i): str(i) * 2 for i in range(20)}
