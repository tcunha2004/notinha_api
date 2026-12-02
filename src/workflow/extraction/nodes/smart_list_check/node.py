import logging

import psycopg

from common.db import connect
from common.names import brand_key
from workflow.extraction.state import GraphState
from workflow.smart_list.names import item_keys

log = logging.getLogger(__name__)

# Checks made around the purchase: from 3 days before to 1 day after its date (params: date, date).
_NEARBY = "(checked_at AT TIME ZONE 'America/Sao_Paulo')::date BETWEEN %s::date - 3 AND %s::date + 1"


def _check_off(conn: psycopg.Connection, user_id: str, purchase_id) -> None:
    """Marks the receipt lines that were on the user's Lista Inteligente and checks those items off."""
    (bought_at,) = conn.execute(
        "SELECT COALESCE(purchased_at, created_at AT TIME ZONE 'America/Sao_Paulo') FROM purchases WHERE id = %s",
        (purchase_id,),
    ).fetchone()  # type: ignore[misc]
    lines = conn.execute(
        """SELECT i.id, pr.name FROM purchase_items i JOIN products pr ON pr.id = i.product_id
           WHERE i.purchase_id = %s""",
        (purchase_id,),
    ).fetchall()
    # On the list now, or checked off by hand around this purchase and not yet confirmed by a receipt.
    # An older check stays a purchase of its own: it must not mark receipts for ever.
    candidates = {
        key
        for (key,) in conn.execute(
            f"""SELECT key FROM smart_list_items WHERE user_id = %s
                UNION SELECT key FROM smart_list_checks WHERE user_id = %s AND {_NEARBY}""",
            (user_id, user_id, bought_at, bought_at),
        )
    }
    keys_of = item_keys(conn, user_id)
    hits = {
        item_id: key
        for item_id, name in lines
        if (key := keys_of.get(brand_key(name), brand_key(name))) in candidates
    }
    if not hits:
        return
    keys = list(set(hits.values()))
    conn.execute(
        "UPDATE purchase_items SET smart_list_hit = true WHERE id = ANY(%s)",
        (list(hits),),
    )
    conn.execute(
        "DELETE FROM smart_list_items WHERE user_id = %s AND key = ANY(%s)",
        (user_id, keys),
    )
    # The receipt has the real date and quantity: it replaces the checks made around that purchase.
    conn.execute(
        f"DELETE FROM smart_list_checks WHERE user_id = %s AND key = ANY(%s) AND {_NEARBY}",
        (user_id, keys, bought_at, bought_at),
    )


def node_smart_list_check(state: GraphState) -> dict:
    # A re-read: the first read already settled the list, and its hits were carried to this purchase by
    # the save node. Settling again would eat list items and checks made since, which belong to other
    # purchases.
    # ponytail: a line the first read missed and the re-read finds is not settled; compare with the
    # old purchase's hits here if that bites.
    if state.get("replace_purchase_id"):
        return {}
    # The receipt is already saved: the list must never fail the upload.
    try:
        with connect() as conn:  # one transaction
            _check_off(conn, state["user_id"], state["uuid"])
    except Exception:
        log.exception("Smart list check failed for purchase %s", state["uuid"])
    return {}
