import pytest

from workflow.extraction.nodes.extract.models import (
    ExtractionOutput,
    Item,
    ItemCategory,
    Product,
)
from workflow.extraction.nodes.interpret import node as interpret_node
from workflow.extraction.nodes.interpret.models import (
    Interpretation,
    InterpretationResponse,
)
from workflow.extraction.nodes.interpret.node import render_items
from workflow.extraction.nodes.interpret.prompts import interpret_system_prompt

SUBLIME = "7896061900167"
PAPEL = Product(
    name="Papel higiênico folha dupla",
    brand="Sublime",
    package_size=12,
    package_unit="un",
)


class FakeLLM:
    """Returns (or raises) the given response, recording the messages it got."""

    def __init__(self, response):
        self.response, self.messages = response, []

    def with_structured_output(self, _):
        return self

    def invoke(self, messages):
        self.messages.append(messages)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def run(monkeypatch, items, response, search_results=None):
    llm = FakeLLM(response)
    monkeypatch.setattr(interpret_node, "LLM", llm)
    state = {
        "data": ExtractionOutput(items=items),
        "search_results": search_results or {},
    }
    return interpret_node.node_interpret(state), llm  # type: ignore[arg-type]


def test_nothing_to_interpret_skips_llm(monkeypatch):
    result, llm = run(
        monkeypatch, [Item(raw_description="X", code=SUBLIME, product=PAPEL)], None
    )
    assert result == {} and llm.messages == []


def test_same_code_is_interpreted_once(monkeypatch):
    items = [
        Item(raw_description="P HIF SUBL FD L12P11", code=SUBLIME) for _ in range(3)
    ]
    items.append(Item(raw_description="PAO FRANC F PROP", code="74933"))
    response = InterpretationResponse(
        items=[
            Interpretation(
                index=0, product=PAPEL, category=ItemCategory.HIGIENE, used_search=True
            ),
            Interpretation(
                index=1,
                product=Product(name="Pão francês"),
                category=ItemCategory.PADARIA,
            ),
        ]
    )
    result, llm = run(
        monkeypatch,
        items,
        response,
        {"07896061900167": [{"title": "Papel Sublime", "content": ""}]},
    )
    text = llm.messages[0][1].content
    assert 'index="0"' in text and 'index="1"' in text and 'index="2"' not in text
    out = result["data"].items
    assert [i.product.name for i in out] == [PAPEL.name] * 3 + ["Pão francês"]
    assert [i.used_search for i in out] == [True, True, True, False]
    assert out[3].category == ItemCategory.PADARIA


def test_lines_without_code_are_each_interpreted(monkeypatch):
    items = [Item(raw_description="BANANA"), Item(raw_description="BANANA")]
    response = InterpretationResponse(
        items=[
            Interpretation(index=0, product=Product(name="Banana")),
            Interpretation(index=1, product=Product(name="Banana")),
        ]
    )
    result, llm = run(monkeypatch, items, response)
    assert 'index="1"' in llm.messages[0][1].content
    assert [i.product.name for i in result["data"].items] == ["Banana", "Banana"]


def test_cached_lines_are_not_sent(monkeypatch):
    items = [
        Item(raw_description="CACHED", code=SUBLIME, product=PAPEL),
        Item(raw_description="PAO"),
    ]
    response = InterpretationResponse(
        items=[Interpretation(index=0, product=Product(name="Pão"))]
    )
    result, llm = run(monkeypatch, items, response)
    assert "CACHED" not in llm.messages[0][1].content
    # The cached line keeps the product the lookup node gave it.
    assert [i.product and i.product.name for i in result["data"].items] == [
        PAPEL.name,
        "Pão",
    ]


def test_render_items_includes_search_results_only_where_found():
    papel, pao = (
        Item(
            raw_description="P HIF SUBL FD L12P11", code=SUBLIME, quantity=1, unit="PT"
        ),
        Item(raw_description="PAO"),
    )
    text = render_items(
        [(SUBLIME, [papel]), ("line-1", [pao])],
        {
            "07896061900167": [
                {
                    "title": "Papel Higiênico Folha Dupla Sublime 30m Leve 12 Pague 11",
                    "content": "12 rolos",
                }
            ]
        },
    )
    first, second = text.split('<item index="1">')
    assert "P HIF SUBL FD L12P11" in first and "1.0 PT" in first
    assert (
        "Papel Higiênico Folha Dupla Sublime 30m Leve 12 Pague 11" in first
        and "12 rolos" in first
    )
    assert "PAO" in second and "<search_results>" not in second


def test_llm_failure_saves_without_products(monkeypatch):
    result, _ = run(
        monkeypatch, [Item(raw_description="PAO")], RuntimeError("Bedrock down")
    )
    assert result == {}


def test_empty_llm_answer_saves_without_products(monkeypatch):
    result, _ = run(monkeypatch, [Item(raw_description="PAO")], None)
    assert result == {}


def test_unknown_index_is_ignored_and_skipped_item_stays_empty(monkeypatch):
    items = [Item(raw_description="PAO"), Item(raw_description="LEITE")]
    response = InterpretationResponse(
        items=[
            Interpretation(index=0, product=Product(name="Pão")),
            Interpretation(index=7, product=Product(name="Fantasma")),
        ]
    )
    result, _ = run(monkeypatch, items, response)
    assert [i.product and i.product.name for i in result["data"].items] == ["Pão", None]


@pytest.mark.parametrize("search_results", [{}, {"07896061900167": []}])
def test_used_search_needs_search_results(monkeypatch, search_results):
    """No key or Tavily down: whatever the LLM says, a guess must not reach the shared cache."""
    response = InterpretationResponse(
        items=[Interpretation(index=0, product=PAPEL, used_search=True)]
    )
    result, _ = run(
        monkeypatch,
        [Item(raw_description="P HIF", code=SUBLIME)],
        response,
        search_results,
    )
    assert result["data"].items[0].used_search is False


def test_prompt_asks_for_null_instead_of_empty_string():
    """An empty string fails validation and would lose the products of the whole receipt."""
    assert "never an empty string" in interpret_system_prompt


def test_prompt_forbids_guessed_and_borrowed_brands():
    """Without a search result the model made up brands, and copied them between lines."""
    assert "never guess a brand" in interpret_system_prompt
    assert (
        "never take a brand or attribute from another item" in interpret_system_prompt
    )
