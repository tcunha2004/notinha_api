"""group_names against the real Postgres, with the LLM faked."""

from datetime import date, datetime

import psycopg
import pytest
from test_interpret_node import FakeLLM
from test_save_node import new_user

from api.config.config import DATABASE_URL
from workflow.extraction.nodes.save.node import brand_key
from workflow.smart_list.nodes.group_names import node as group_node
from workflow.smart_list.nodes.group_names.models import Grouping, GroupingResponse
from workflow.smart_list.state import Line

pytestmark = pytest.mark.usefixtures("test_db")


def q(sql, *args):
    with psycopg.connect(DATABASE_URL) as conn:
        cur = conn.execute(sql, args)
        return cur.fetchall() if cur.description else None


def line(name, day=1):
    return Line(
        brand_key(name),
        name,
        "LATICÍNIOS",
        None,
        datetime(2026, 11, day, 10),
        6,
        "UN",
        30.0,
        1000,
        "ml",
    )


def known(user_id, name_key, item_key, item_name):
    q(
        "INSERT INTO smart_list_names VALUES (%s, %s, %s, %s)",
        user_id,
        name_key,
        item_key,
        item_name,
    )


def run(user_id, lines):
    return group_node.node_group_names(
        {"user_id": user_id, "today": date(2026, 11, 15), "lines": lines}
    )


def recording(monkeypatch, answer):
    calls = []

    def fake(names, items):
        calls.append((names, items))
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(group_node, "group", fake)
    return calls


def test_new_names_are_grouped_once_and_kept(monkeypatch):
    user_id = new_user()
    calls = recording(
        monkeypatch,
        {"Leite integral": "Leite integral", "Leite UHT integral": "Leite integral"},
    )
    lines = [line("Leite integral", 1), line("Leite UHT integral", 8)]
    out = run(user_id, lines)
    assert [(l.key, l.name) for l in out["lines"]] == [
        ("leite integral", "Leite integral")
    ] * 2
    assert calls == [(["Leite integral", "Leite UHT integral"], [])]
    run(user_id, lines)  # every name known now: no second LLM call
    assert len(calls) == 1


def test_a_new_name_joins_an_existing_item_with_its_spelling(monkeypatch):
    user_id = new_user()
    known(user_id, "cafe", "cafe", "Café")
    calls = recording(monkeypatch, {"Café em pó": "café"})
    [out] = run(user_id, [line("Café em pó")])["lines"]
    assert (out.key, out.name) == ("cafe", "Café")
    assert calls == [(["Café em pó"], ["Café"])]


def test_llm_failure_or_missing_answer_keeps_the_name_and_saves_nothing(monkeypatch):
    for answer in (RuntimeError("bedrock down"), {}, {"Leite UHT integral": "  "}):
        user_id = new_user()
        recording(monkeypatch, answer)
        [out] = run(user_id, [line("Leite UHT integral")])["lines"]
        assert (out.key, out.name) == ("leite uht integral", "Leite UHT integral")
        assert q("SELECT 1 FROM smart_list_names WHERE user_id = %s", user_id) == []


def test_only_this_users_items_reach_the_llm(monkeypatch):
    user_id, other = new_user(), new_user()
    known(other, "cerveja", "cerveja", "Cerveja")
    known(user_id, "cafe", "cafe", "Café")
    calls = recording(monkeypatch, {})
    run(user_id, [line("Leite integral")])
    assert calls[0][1] == ["Café"]


def test_group_sends_new_names_and_existing_items_to_the_llm(monkeypatch):
    llm = FakeLLM(GroupingResponse(groups=[Grouping(name="Café em pó", item="Café")]))
    monkeypatch.setattr(group_node, "LLM", llm)
    assert group_node.group(["Café em pó"], ["Café"]) == {"Café em pó": "Café"}
    text = llm.messages[0][1].content
    assert "<existing_items>\n- Café\n</existing_items>" in text
    assert "<new_names>\n- Café em pó\n</new_names>" in text


def test_group_ignores_names_it_was_not_asked(monkeypatch):
    llm = FakeLLM(
        GroupingResponse(
            groups=[
                Grouping(name="Outro", item="X"),
                Grouping(name="Café", item=" Café "),
            ]
        )
    )
    monkeypatch.setattr(group_node, "LLM", llm)
    assert group_node.group(["Café"], []) == {"Café": "Café"}


def test_group_matches_the_echoed_name_ignoring_case_and_spacing(monkeypatch):
    llm = FakeLLM(
        GroupingResponse(groups=[Grouping(name=" café  EM pó ", item="Café")])
    )
    monkeypatch.setattr(group_node, "LLM", llm)
    assert group_node.group(["Café em pó"], []) == {"Café em pó": "Café"}
