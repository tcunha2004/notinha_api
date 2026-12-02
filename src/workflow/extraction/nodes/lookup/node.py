import logging
from concurrent.futures import ThreadPoolExecutor, wait

import httpx

from common.db import connect
from common.settings import TAVILY_API_KEY
from workflow.extraction.nodes.extract.models import Item, ItemCategory, Product
from workflow.extraction.state import GraphState

log = logging.getLogger(__name__)

SEARCH_BUDGET = (
    10  # seconds for all the searches of a receipt together: the user is waiting
)


def gtin_key(code: str | None) -> str | None:
    """14-digit cache key of a valid global barcode (EAN/GTIN), else None."""
    code = (code or "").strip()
    if not (code.isascii() and code.isdigit() and len(code) in (8, 12, 13, 14)):
        return None
    # GS1 check digit: a code misread from the photo doesn't pass.
    digits = [int(c) for c in code]
    total = sum(
        d * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(digits[:-1]))
    )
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


def search_all(codes: dict[str, str]) -> dict[str, list[dict]]:
    """{key: results} for each {key: code}, in parallel. What isn't back within SEARCH_BUDGET is []."""
    pool = ThreadPoolExecutor(max_workers=16)
    futures = {
        key: pool.submit(_search_or_nothing, code) for key, code in codes.items()
    }
    done, late = wait(futures.values(), timeout=SEARCH_BUDGET)
    pool.shutdown(
        wait=False, cancel_futures=True
    )  # running requests end by their own timeout
    if late:
        log.warning(
            "%d barcode searches did not finish in %ss", len(late), SEARCH_BUDGET
        )
    return {key: f.result() if f in done else [] for key, f in futures.items()}


def cached_products(keys: list[str]) -> dict[str, tuple[Product, str | None]]:
    """{gtin: (product, category)} for the keys the gtins cache knows. The cache is global and holds
    values, not rows: the save node makes each user's own product from them."""
    with connect() as conn:
        rows = conn.execute(
            """SELECT gtin, name, brand, package_size::float8, package_unit, category::text
               FROM gtins WHERE gtin = ANY(%s)""",
            (keys,),
        ).fetchall()
    return {
        gtin: (
            Product(name=name, brand=brand, package_size=size, package_unit=unit),
            category,
        )
        for gtin, name, brand, size, unit, category in rows
    }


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
            item.product, category = hits[key]
            item.category = ItemCategory(category) if category else None

    misses = sorted(printed.keys() - hits.keys())
    results = (
        search_all({k: printed[k] for k in misses}) if TAVILY_API_KEY and misses else {}
    )
    return {"data": resolved, "search_results": results}
