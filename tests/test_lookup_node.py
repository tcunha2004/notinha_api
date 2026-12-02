import threading
import time

import httpx
import pytest

from workflow.extraction.nodes.extract.models import (
    ExtractionOutput,
    Item,
    ItemCategory,
    Product,
    TranscribedItem,
)
from workflow.extraction.nodes.lookup import node as lookup_node
from workflow.extraction.nodes.lookup.node import gtin_key

SUBLIME = "7896061900167"  # valid EAN-13 (Papel higiênico Sublime)


@pytest.mark.parametrize(
    "code, key",
    [
        (SUBLIME, "07896061900167"),
        (f" {SUBLIME} ", "07896061900167"),
        ("96385074", "00000096385074"),  # GTIN-8
        ("036000291452", "00036000291452"),  # GTIN-12
        ("17896061900164", "17896061900164"),  # GTIN-14
        ("7698021980479", None),  # check digit wrong (misread 7898…)
        ("40141115416", None),  # 11 digits
        ("74933", None),  # store-internal code
        ("2000000000008", None),  # restricted circulation, 13 digits
        ("200000000004", None),  # restricted circulation, 12 digits
        ("78960619001A7", None),
        ("", None),
        (None, None),
    ],
)
def test_gtin_key(code, key):
    assert gtin_key(code) == key


def run(monkeypatch, codes, cache=None, search=None, key="key"):
    """node_lookup over lines with these codes; returns (result, searched codes)."""
    searched = []

    def fake_search(code):
        searched.append(code)
        return (
            search(code) if search else [{"title": f"Produto {code}", "content": "..."}]
        )

    monkeypatch.setattr(lookup_node, "TAVILY_API_KEY", key)
    monkeypatch.setattr(lookup_node, "search_gtin", fake_search)
    monkeypatch.setattr(
        lookup_node,
        "cached_products",
        lambda keys: {k: v for k, v in (cache or {}).items() if k in keys},
    )
    data = ExtractionOutput(
        items=[
            TranscribedItem(raw_description=f"L{n}", code=c)
            for n, c in enumerate(codes)
        ]
    )
    return lookup_node.node_lookup({"data": data}), searched  # type: ignore[arg-type]


def test_lines_become_items(monkeypatch):
    result, _ = run(monkeypatch, ["74933"])
    [item] = result["data"].items
    assert isinstance(item, Item) and (item.raw_description, item.code) == (
        "L0",
        "74933",
    )


def test_cache_hit_fills_the_product_and_skips_search(monkeypatch):
    papel = Product(
        name="Papel higiênico", brand="Sublime", package_size=12, package_unit="un"
    )
    result, searched = run(
        monkeypatch, [SUBLIME], cache={"07896061900167": (papel, "HIGIENE PESSOAL")}
    )
    [item] = result["data"].items
    assert (item.product, item.category) == (papel, ItemCategory.HIGIENE)
    assert not item.used_search  # a cache hit never writes the cache again
    assert searched == [] and result["search_results"] == {}


def test_cached_category_can_be_null(monkeypatch):
    papel = Product(name="Papel higiênico")
    result, _ = run(monkeypatch, [SUBLIME], cache={"07896061900167": (papel, None)})
    assert (result["data"].items[0].product, result["data"].items[0].category) == (
        papel,
        None,
    )


def test_misses_are_searched_once_per_code(monkeypatch):
    result, searched = run(
        monkeypatch, [SUBLIME, SUBLIME, SUBLIME, "74933", "40141115416"]
    )
    assert searched == [SUBLIME]
    assert result["search_results"] == {
        "07896061900167": [{"title": f"Produto {SUBLIME}", "content": "..."}]
    }


def test_search_failure_keeps_going(monkeypatch):
    def down(code):
        raise httpx.ConnectError("down")

    result, _ = run(monkeypatch, [SUBLIME], search=down)
    assert result["search_results"] == {"07896061900167": []}
    assert result["data"].items[0].product is None


def test_without_tavily_key_only_the_cache_is_used(monkeypatch):
    result, searched = run(monkeypatch, [SUBLIME], key=None)
    assert searched == [] and result["search_results"] == {}


def test_no_valid_codes_skips_cache_and_search(monkeypatch):
    def no_db(keys):
        raise AssertionError("cache queried without a valid barcode")

    monkeypatch.setattr(lookup_node, "cached_products", no_db)
    monkeypatch.setattr(lookup_node, "search_gtin", no_db)
    data = ExtractionOutput(
        items=[
            TranscribedItem(raw_description="PAO FRANC", code="74933"),
            TranscribedItem(raw_description="BANANA"),
        ]
    )
    result = lookup_node.node_lookup({"data": data})  # type: ignore[arg-type]
    assert [type(i) for i in result["data"].items] == [Item, Item]
    assert result["search_results"] == {}


def test_search_gtin_trims_tavily_results(monkeypatch):
    body = {
        "results": [
            {"title": "Papel Sublime", "content": "x" * 400, "url": "u"},
            {"title": None},
        ]
    }
    monkeypatch.setattr(
        lookup_node.httpx,
        "post",
        lambda url, **kw: httpx.Response(
            200, json=body, request=httpx.Request("POST", url)
        ),
    )
    assert lookup_node.search_gtin(SUBLIME) == [
        {"title": "Papel Sublime", "content": "x" * 300},
        {"title": "", "content": ""},
    ]


def test_slow_search_does_not_hold_the_upload(monkeypatch):
    release = threading.Event()

    def slow(code):
        if code != SUBLIME:
            release.wait(5)
        return [{"title": code, "content": ""}]

    monkeypatch.setattr(lookup_node, "SEARCH_BUDGET", 0.2)
    started = time.monotonic()
    try:
        result, _ = run(monkeypatch, [SUBLIME, "96385074"], search=slow)
    finally:
        release.set()
    assert time.monotonic() - started < 2
    # What answered in time is kept; the rest goes on uninformed.
    assert result["search_results"] == {
        "00000096385074": [],
        "07896061900167": [{"title": SUBLIME, "content": ""}],
    }
