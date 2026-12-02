"""Lista Inteligente: the day's list (written by workflow/smart_list), checking items off and the
"Falta a nota" warning."""

from typing import Annotated
from uuid import UUID

import psycopg
import redis
from fastapi import APIRouter, Depends, HTTPException, Response

from api.auth.auth import get_redis
from api.background.smart_list import is_refreshing
from api.purchases.router import User, _when
from common.db import connect
from common.names import brand_key
from workflow.smart_list.cycles import MIN_DAYS, StoreTotal, rank_stores
from workflow.smart_list.names import item_keys

router = APIRouter(prefix="/smart_list", tags=["smart_list"])

_ITEMS_SQL = """
    SELECT s.id, s.name, s.category::text AS category, s.typical_quantity::float8 AS typical_quantity,
           s.typical_unit, s.interval_days::float8 AS interval_days, s.last_bought_at, s.prices,
           EXISTS (SELECT 1 FROM smart_list_checks c
                   WHERE c.user_id = s.user_id AND c.key = s.key AND c.checked_at > s.created_at) AS checked
    FROM smart_list_items s WHERE s.user_id = %s ORDER BY s.urgency DESC"""

_STORES_SQL = f"""
    SELECT DISTINCT st.id::text AS id, st.name, st.logo
    FROM stores st JOIN purchases p ON p.store_id = st.id
    WHERE p.user_id = %s AND {_when("p")} >= current_date - 90"""

# Checks a daily run found without a receipt, and still without one.
_WARNING_SQL = """
    SELECT count(DISTINCT c.key) AS count, min(c.checked_at) AS since
    FROM smart_list_checks c
    WHERE c.user_id = %s AND c.warned AND NOT c.dismissed
      AND NOT EXISTS (SELECT 1 FROM purchases p
                      WHERE p.user_id = c.user_id AND p.created_at > c.checked_at)"""

_HISTORY_SQL = f"""
    SELECT pr.name, ({_when("p")})::date AS day
    FROM purchase_items i
    JOIN purchases p ON p.id = i.purchase_id
    JOIN products pr ON pr.id = i.product_id
    WHERE p.user_id = %s AND {_when("p")} >= current_date - 365"""


def _store_totals(
    items: list[dict], stores: list[dict]
) -> tuple[list[dict], float | None]:
    """The stores that price at least one item (never R$ 0 for "no price"), best first, and the savings."""
    totals = []
    for store in stores:
        prices = [i["prices"][store["id"]] for i in items if store["id"] in i["prices"]]
        if prices:
            totals.append(StoreTotal(store["id"], round(sum(prices), 2), len(prices)))
    ranked, saving = rank_stores(totals)
    by_id = {s["id"]: s for s in stores}
    return [
        {**by_id[t.store_id], "total": t.total, "covered": t.covered} for t in ranked
    ], saving


def load_smart_list(user_id: str) -> dict:
    with connect(dict_rows=True) as conn:
        items = conn.execute(_ITEMS_SQL, (user_id,)).fetchall()
        stores = conn.execute(_STORES_SQL, (user_id,)).fetchall()
        warning = conn.execute(_WARNING_SQL, (user_id,)).fetchone()
        history = conn.execute(_HISTORY_SQL, (user_id,)).fetchall()
        keys = item_keys(conn, user_id)

    ranked, saving = _store_totals(items, stores)  # type: ignore[arg-type]
    for item in items:
        del item["prices"]  # type: ignore[attr-defined]
    days: dict[str, set] = {}
    for row in history:
        name_key = brand_key(row["name"])  # type: ignore[call-overload]
        days.setdefault(keys.get(name_key, name_key), set()).add(row["day"])  # type: ignore[call-overload]
    return {
        "items": items,
        "stores": ranked,
        "saving": saving,
        "warning": warning if warning["count"] else None,  # type: ignore[index]
        "progress": min(MIN_DAYS, max(map(len, days.values()), default=0)),
    }


@router.get("")
def get_smart_list(user_id: User, r: Annotated[redis.Redis, Depends(get_redis)]):
    # `refreshing`: a list is being generated right now (after a receipt), so an empty list is not final.
    return {**load_smart_list(user_id), "refreshing": is_refreshing(r, user_id)}


def _require_item(conn: psycopg.Connection, item_id: UUID, user_id: str) -> None:
    """404 unless the item is the user's. Locks it until commit, so two requests for the same item
    run one after the other (otherwise both would insert a check: a double purchase)."""
    if not conn.execute(
        "SELECT 1 FROM smart_list_items WHERE id = %s AND user_id = %s FOR UPDATE",
        (item_id, user_id),
    ).fetchone():
        raise HTTPException(status_code=404, detail="Item not found")


@router.post("/items/{item_id}/check", status_code=204)
def check_item(item_id: UUID, user_id: User):
    """Idempotent: the app resends checks made offline."""
    with connect() as conn:
        _require_item(conn, item_id, user_id)
        conn.execute(
            """INSERT INTO smart_list_checks (user_id, key, amount, measure)
               SELECT s.user_id, s.key, s.typical_amount, s.measure FROM smart_list_items s
               WHERE s.id = %s AND NOT EXISTS (
                   SELECT 1 FROM smart_list_checks c
                   WHERE c.user_id = s.user_id AND c.key = s.key AND c.checked_at > s.created_at)""",
            (item_id,),
        )
    return Response(status_code=204)


@router.delete("/items/{item_id}/check", status_code=204)
def uncheck_item(item_id: UUID, user_id: User):
    with connect() as conn:
        _require_item(conn, item_id, user_id)
        conn.execute(
            """DELETE FROM smart_list_checks c USING smart_list_items s
               WHERE s.id = %s AND c.user_id = s.user_id AND c.key = s.key
                 AND c.checked_at > s.created_at""",
            (item_id,),
        )
    return Response(status_code=204)


@router.post("/warning/dismiss", status_code=204)
def dismiss_warning(user_id: User):
    """ "Não tenho a nota": the checks keep counting as purchases, the warning goes away."""
    with connect() as conn:
        conn.execute(
            "UPDATE smart_list_checks SET dismissed = true WHERE user_id = %s AND warned",
            (user_id,),
        )
    return Response(status_code=204)
