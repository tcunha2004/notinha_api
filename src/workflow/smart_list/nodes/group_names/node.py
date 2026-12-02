"""Maps each product name of the user to the item of their shopping list ("Café em pó" -> "Café").

# ponytail: a name's item is decided once and kept; regrouping needs a manual fix in smart_list_names.
"""

import dataclasses
import logging

from langchain_core.messages import HumanMessage, SystemMessage

from common.db import connect
from common.names import brand_key
from workflow.config import GROUPING_LLM as LLM
from workflow.smart_list.nodes.group_names.models import GroupingResponse
from workflow.smart_list.nodes.group_names.prompts import (
    group_system_prompt,
    group_user_prompt,
)
from workflow.smart_list.state import GraphState

log = logging.getLogger(__name__)


def group(names: list[str], items: list[str]) -> dict[str, str]:
    """{new name: item name} from the LLM. Only asked names, never a blank item. May raise."""
    # ponytail: one LLM call with every new name; batch it if a first run ever sends hundreds.
    rendered = (
        "<existing_items>\n"
        + ("\n".join(f"- {i}" for i in items) or "(none)")
        + "\n</existing_items>\n\n<new_names>\n"
        + "\n".join(f"- {n}" for n in names)
        + "\n</new_names>"
    )
    response = LLM.with_structured_output(GroupingResponse).invoke(
        [
            SystemMessage(content=group_system_prompt),
            HumanMessage(content=group_user_prompt + rendered),
        ]
    )
    if response is None:
        return {}
    asked = {
        brand_key(n): n for n in names
    }  # the echoed name may differ in case or spacing
    return {
        asked[brand_key(g.name)]: g.item.strip()
        for g in response.groups  # type: ignore[union-attr]
        if brand_key(g.name) in asked and g.item.strip()
    }


def node_group_names(state: GraphState) -> dict:
    """Gives every line the key and name of its list item. New names go through the LLM once and are kept;
    when the LLM fails or skips a name, it stays its own item for this run and nothing is saved (retried next run)."""
    user_id = state["user_id"]
    lines = state["lines"]  # type: ignore[typeddict-item]
    # The LLM call sits between two short checkouts: a pooled connection (and an open transaction)
    # must not wait on the network.
    with connect() as conn:
        known = {
            name_key: (item_key, item_name)
            for name_key, item_key, item_name in conn.execute(
                "SELECT name_key, item_key, item_name FROM smart_list_names WHERE user_id = %s",
                (user_id,),
            )
        }
    new = {
        l.key: l.name for l in lines if l.key not in known
    }  # oldest first: the latest spelling wins
    chosen: dict[str, str] = {}
    if new:
        try:
            chosen = group(
                list(new.values()), sorted({name for _, name in known.values()})
            )
        except Exception:
            log.exception("Grouping names failed for %s", user_id)
    saved = []
    for name_key, name in new.items():
        if not (item := chosen.get(name, "").strip()):
            continue
        item_key = brand_key(item)
        item_name = next((n for k, n in known.values() if k == item_key), item)
        saved.append((user_id, name_key, item_key, item_name))
        known[name_key] = (item_key, item_name)
    if saved:
        with connect() as conn:
            conn.cursor().executemany(
                """INSERT INTO smart_list_names (user_id, name_key, item_key, item_name)
                   VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                saved,
            )
    mapped = [(l, known.get(l.key, (l.key, l.name))) for l in lines]
    return {
        "lines": [
            dataclasses.replace(l, key=key, name=name) for l, (key, name) in mapped
        ]
    }
