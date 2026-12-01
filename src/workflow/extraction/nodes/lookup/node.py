import logging
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import httpx
import psycopg

from workflow.extraction.nodes.extract.models import Item, ItemCategory
from workflow.extraction.state import GraphState
from api.config.config import DATABASE_URL, TAVILY_API_KEY

log = logging.getLogger(__name__)


def gtin_key(code: str | None) -> str | None:
    """14-digit cache key of a valid global barcode (EAN/GTIN), else None."""
    code = (code or "").strip()
    if not (code.isascii() and code.isdigit() and len(code) in (8, 12, 13, 14)):
        return None
    # GS1 check digit: a code misread from the photo doesn't pass.
    digits = [int(c) for c in code]
    total = sum(d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digits[:-1])))
    if (10 - total % 10) % 10 != digits[-1]:
        return None
    # Prefix 2 is restricted circulation: the store's own code (e.g. scale labels), meaningless elsewhere.
    if len(code) in (12, 13) and code.startswith("2"):
        return None
    return code.zfill(14)


def search_gtin(code: str) -> list[dict]:
    """Web pages about this barcode, as {title, content}. Raises httpx.HTTPError on failure."""
    r = httpx.post(
        "https://api.tavily.com/search",
        headers={"Authorization": f"Bearer {TAVILY_API_KEY}"},
        json={"query": code, "max_results": 5},
        timeout=15,
    )
    r.raise_for_status()
    return [
        {"title": x.get("title") or "", "content": (x.get("content") or "")[:300]}
        for x in r.json().get("results") or []
    ]


def _search_or_nothing(code: str) -> list[dict]:
    # A failed search must never block saving the receipt.
    try:
        return search_gtin(code)
    except httpx.HTTPError, ValueError:
        log.exception("Barcode search failed for %s", code)
        return []


def cached_products(keys: list[str]) -> dict[str, tuple[UUID, str | None]]:
    """{gtin: (product_id, category)} for the keys the gtins cache knows."""
    with psycopg.connect(DATABASE_URL) as conn:
        rows = conn.execute(
            "SELECT gtin, product_id, category::text FROM gtins WHERE gtin = ANY(%s)", (keys,)
        ).fetchall()
    return {gtin: (product_id, category) for gtin, product_id, category in rows}


def node_lookup(state: GraphState) -> dict:
    data = state["data"]  # type: ignore[typeddict-item]
    items = [Item(**i.model_dump()) for i in data.items]
    resolved = data.model_copy(update={"items": items})

    # key -> code as printed: a barcode repeated on several lines is looked up once.
    printed = {k: i.code.strip() for i in items if i.code and (k := gtin_key(i.code))}
    if not printed:
        return {"data": resolved, "search_results": {}}

    hits = cached_products(sorted(printed))
    for item in items:
        if (key := gtin_key(item.code)) in hits:
            item.product_id, category = hits[key]
            item.category = ItemCategory(category) if category else None

    misses = sorted(printed.keys() - hits.keys())
    results: dict[str, list[dict]] = {}
    if TAVILY_API_KEY and misses:
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = dict(zip(misses, pool.map(_search_or_nothing, (printed[k] for k in misses))))
    return {"data": resolved, "search_results": results}
