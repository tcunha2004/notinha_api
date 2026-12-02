import io
from uuid import uuid4

import pytest
from PIL import Image

from workflow.extraction import graph as graph_module
from workflow.extraction.graph import Graph
from workflow.extraction.nodes.extract import node as extract_node
from workflow.extraction.nodes.extract.models import (
    ExtractionOutput,
    ExtractionResponse,
    Item,
    Product,
    Store,
    TranscribedItem,
)
from workflow.extraction.nodes.extract.prompts import extract_system_prompt
from workflow.extraction.state import GraphState, MediaType, SaveStatus

_buf = io.BytesIO()
Image.new("RGB", (4, 4)).save(_buf, "JPEG")
TINY_JPEG = _buf.getvalue()

ITEM = TranscribedItem(raw_description="CAFE PILAO 500G", total_amount=19.9)
FULL = ExtractionOutput(
    store=Store(name="Mercado", id="1", address="Rua A"), items=[ITEM]
)
PARTIAL = ExtractionOutput(store=Store(name="Mercado"), items=[ITEM])


class FakeLLM:
    """Returns the given responses in order, counting calls."""

    def __init__(self, *responses):
        self.responses, self.calls = list(responses), 0

    def with_structured_output(self, _):
        return self

    def invoke(self, _):
        self.calls += 1
        return self.responses.pop(0)


def run(monkeypatch, *responses):
    llm = FakeLLM(*responses)
    monkeypatch.setattr(extract_node, "LLM", llm)
    llm.checks = []
    llm.order = []

    def record(name):
        return lambda state: llm.order.append(name) or {}

    monkeypatch.setattr(graph_module, "node_lookup", record("lookup"))
    monkeypatch.setattr(graph_module, "node_interpret", record("interpret"))
    monkeypatch.setattr(graph_module, "node_store_logo", record("store_logo"))
    monkeypatch.setattr(graph_module, "node_save", record("save"))
    monkeypatch.setattr(
        graph_module,
        "node_smart_list_check",
        lambda state: (
            llm.order.append("smart_list_check")
            or llm.checks.append(state["uuid"])
            or {}
        ),
    )
    state: GraphState = {
        "uuid": uuid4(),
        "user_id": "u1",
        "image": TINY_JPEG,
        "media_type": MediaType.JPG,
    }
    return Graph().compiler.invoke(state), llm


def test_no_data_raises(monkeypatch):
    with pytest.raises(extract_node.UnreadableInvoice):
        run(monkeypatch, ExtractionResponse(missing=True, data=None))


def test_no_items_raises(monkeypatch):
    # Scribbled-over receipt: only the total and payment at the bottom were readable.
    with pytest.raises(extract_node.UnreadableInvoice):
        run(monkeypatch, ExtractionResponse(missing=True, data=ExtractionOutput()))


def test_invalid_receipt_raises_without_retry(monkeypatch):
    # Only one response: a retry would pop an empty list (IndexError), not InvalidInvoice.
    with pytest.raises(extract_node.InvalidInvoice):
        run(monkeypatch, ExtractionResponse(invalid=True))


def test_full_data_saves_ok(monkeypatch):
    result, llm = run(monkeypatch, ExtractionResponse(data=FULL))
    assert (result["save_status"], result["data"], llm.calls) == (
        SaveStatus.OK,
        FULL,
        1,
    )


def test_partial_then_full_retries(monkeypatch):
    result, llm = run(
        monkeypatch,
        ExtractionResponse(missing=True, data=PARTIAL),
        ExtractionResponse(data=FULL),
    )
    assert (result["save_status"], result["data"], llm.calls) == (
        SaveStatus.OK,
        FULL,
        2,
    )


def test_partial_until_limit_saves_review(monkeypatch):
    responses = [
        ExtractionResponse(missing=True, data=PARTIAL)
    ] * extract_node.MAX_EXTRACTION_TRIES
    result, llm = run(monkeypatch, *responses)
    assert result["save_status"] == SaveStatus.REVIEW
    assert result["data"] == PARTIAL
    assert llm.calls == extract_node.MAX_EXTRACTION_TRIES


def test_smart_list_check_runs_after_save(monkeypatch):
    _, llm = run(monkeypatch, ExtractionResponse(data=FULL))
    assert len(llm.checks) == 1


def test_extraction_schema_only_transcribes():
    defs = ExtractionResponse.model_json_schema()["$defs"]
    assert set(defs["TranscribedItem"]["properties"]) == {
        "code",
        "raw_description",
        "quantity",
        "unit",
        "unit_price",
        "discount",
        "total_amount",
    }
    assert "Item" not in defs and "Product" not in defs and "ItemCategory" not in defs


def test_extraction_output_keeps_interpreted_items():
    item = Item(raw_description="CAFE", product=Product(name="Café"))
    assert ExtractionOutput(items=[item]).items[0].product.name == "Café"  # type: ignore[attr-defined]


def test_extract_prompt_has_no_interpretation():
    assert "<product>" not in extract_system_prompt
    assert "<category>" not in extract_system_prompt


def test_nodes_run_in_order(monkeypatch):
    _, llm = run(monkeypatch, ExtractionResponse(data=FULL))
    assert llm.order == [
        "lookup",
        "interpret",
        "store_logo",
        "save",
        "smart_list_check",
    ]


def test_retry_goes_back_to_extract_before_lookup(monkeypatch):
    _, llm = run(
        monkeypatch,
        ExtractionResponse(missing=True, data=PARTIAL),
        ExtractionResponse(data=FULL),
    )
    assert (llm.calls, llm.order[0]) == (2, "lookup")
