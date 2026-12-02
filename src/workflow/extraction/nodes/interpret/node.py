import logging
from typing import cast

from langchain_core.messages import HumanMessage, SystemMessage

from workflow.config import LLM
from workflow.extraction.nodes.extract.models import Item
from workflow.extraction.nodes.interpret.models import InterpretationResponse
from workflow.extraction.nodes.interpret.prompts import (
    interpret_system_prompt,
    interpret_user_prompt,
)
from workflow.extraction.nodes.lookup.node import gtin_key
from workflow.extraction.state import GraphState

log = logging.getLogger(__name__)


def render_items(
    entries: list[tuple[str, list[Item]]], search_results: dict[str, list[dict]]
) -> str:
    """One <item> block per entry, numbered by its position. A group is described by its first line."""
    blocks = []
    for n, (_, group) in enumerate(entries):
        item = group[0]
        lines = [f'<item index="{n}">', f"raw_description: {item.raw_description}"]
        if item.quantity is not None:
            lines.append(f"quantity: {item.quantity} {item.unit or ''}".rstrip())
        if results := search_results.get(gtin_key(item.code)):  # type: ignore[arg-type]
            lines.append("<search_results>")
            lines += [f"- {r['title']}: {r['content']}" for r in results]
            lines.append("</search_results>")
        lines.append("</item>")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def node_interpret(state: GraphState) -> dict:
    data = state["data"]  # type: ignore[typeddict-item]
    items = cast(
        list[Item], data.items
    )  # the lookup node turned every line into an Item

    # Lines the cache didn't resolve; a repeated barcode is one entry.
    groups: dict[str, list[int]] = {}
    for n, item in enumerate(items):
        if item.product is None:  # the lookup node fills it from the gtins cache
            groups.setdefault(item.code or f"line-{n}", []).append(n)
    if not groups:
        return {}
    keys = list(groups)  # the index the LLM sees is the position here

    entries = [(k, [items[p] for p in groups[k]]) for k in keys]
    search_results = state.get("search_results", {})
    # Without products the receipt is still worth saving: a failed call never fails the upload.
    try:
        response = LLM.with_structured_output(InterpretationResponse).invoke(
            [
                SystemMessage(content=interpret_system_prompt),
                HumanMessage(
                    content=interpret_user_prompt
                    + render_items(entries, search_results)
                ),
            ]
        )
    except Exception:
        log.exception("Interpret failed for purchase %s", state.get("uuid"))
        return {}
    if response is None:
        log.error("Interpret failed for purchase %s", state.get("uuid"))
        return {}

    updated = list(items)
    for r in response.items:  # type: ignore[union-attr]
        if 0 <= r.index < len(keys):
            for p in groups[keys[r.index]]:
                # used_search opens the shared cache: the LLM can't claim it for an item it got no results for.
                searched = bool(search_results.get(gtin_key(items[p].code)))  # type: ignore[arg-type]
                updated[p] = items[p].model_copy(
                    update={
                        "product": r.product,
                        "category": r.category,
                        "used_search": r.used_search and searched,
                    }
                )
    return {"data": data.model_copy(update={"items": updated})}
