import logging
import re

import httpx

from common.db import connect
from common.settings import TAVILY_API_KEY
from workflow.extraction.state import GraphState

log = logging.getLogger(__name__)


def pick_logo(images: list[dict]) -> str | None:
    """First image that Tavily describes (or names) as a logo. No logo is better than a wrong photo."""
    # ponytail: naive word match (so "catalogo" is not a logo); let the LLM choose among the descriptions if it picks badly.
    for image in images:
        url = image.get("url") or ""
        text = f"{image.get('description') or ''} {url}"
        text = re.sub(
            r"([a-z])([A-Z])", r"\1 \2", text
        ).lower()  # BrandLogo -> brand logo
        if url.lower().startswith(("https://", "http://")) and re.search(
            r"(?<![a-z])logo(?:s|tipos?|marca)?(?![a-z])", text
        ):
            return (
                "https://" + url.split("://", 1)[1]
            )  # the https app can't show http images
    return None


def brand_name(cnpj: str, fallback: str | None) -> str | None:
    """The receipt prints the legal name ("DMA DISTRIBUIDORA S/A"); the brand ("EPA") comes from the CNPJ registry."""
    key = re.sub(r"[^0-9A-Z]", "", cnpj.upper())  # alphanumeric CNPJ: keep the letters
    r = httpx.get(f"https://brasilapi.com.br/api/cnpj/v1/{key}", timeout=10)
    return (r.json().get("nome_fantasia") if r.is_success else None) or fallback


def search_logo(query: str) -> str | None:
    """Logo URL for the query, or None when the search has none. Raises httpx.HTTPError on failure."""
    r = httpx.post(
        "https://api.tavily.com/search",
        headers={"Authorization": f"Bearer {TAVILY_API_KEY}"},
        json={
            "query": query,
            "include_images": True,
            "include_image_descriptions": True,
            "max_results": 5,
        },
        timeout=15,
    )
    r.raise_for_status()
    return pick_logo(r.json().get("images") or [])


def find_logo(cnpj: str, legal_name: str | None) -> str | None:
    name = brand_name(cnpj, legal_name)
    return search_logo(f"{name} loja logo") if name else None


def node_store_logo(state: GraphState) -> dict:
    store = state["data"].store  # type: ignore[typeddict-item]
    if not TAVILY_API_KEY or not store or not store.id:
        return {}

    # Search once per store of the user: their next receipt from the same CNPJ reuses the saved logo.
    # Never another user's row: a fake name under a real CNPJ must not feed anyone else's logo.
    with connect() as conn:
        row = conn.execute(
            "SELECT logo FROM stores WHERE user_id = %s AND cnpj = %s",
            (state["user_id"], store.id),
        ).fetchone()
    if row and row[0]:
        return {}

    # The logo is a nice-to-have: a failed search must never block saving the receipt.
    try:
        logo = find_logo(store.id, store.name)
    except httpx.HTTPError, ValueError:
        log.exception("Store logo search failed for %s", store.id)
        return {}
    return {"store_logo": logo} if logo else {}
