import psycopg

from api.config.config import DATABASE_URL
from workflow.extraction.nodes.save.node import brand_key
from workflow.smart_list.state import Check, GraphState, Line

# When the purchase happened; unreadable date: the upload time. Same as _when() in api/purchases/router.py.
_WHEN = "COALESCE(p.purchased_at, p.created_at AT TIME ZONE 'America/Sao_Paulo')"


def node_load_history(state: GraphState) -> dict:
    args = (state["user_id"], state["today"])
    with psycopg.connect(DATABASE_URL) as conn:
        lines = conn.execute(
            f"""SELECT pr.name, i.category::text, p.store_id::text, {_WHEN} AS at,
                       i.quantity::float8, i.unit, i.total_amount::float8,
                       pr.package_size::float8, pr.package_unit
                FROM purchase_items i
                JOIN purchases p ON p.id = i.purchase_id
                JOIN products pr ON pr.id = i.product_id
                WHERE p.user_id = %s AND {_WHEN} >= %s::date - 365
                ORDER BY at, i.position""",
            args,
        ).fetchall()
        checks = conn.execute(
            """SELECT key, checked_at AT TIME ZONE 'America/Sao_Paulo', amount::float8, measure
               FROM smart_list_checks WHERE user_id = %s AND checked_at >= %s::date - 365""",
            args,
        ).fetchall()
        days = conn.execute(
            f"""SELECT ({_WHEN})::date, count(i.id) FROM purchases p
                LEFT JOIN purchase_items i ON i.purchase_id = p.id
                WHERE p.user_id = %s AND {_WHEN} >= %s::date - 90
                  AND ({_WHEN})::date <= %s::date  -- a misread future date must not move the next trip
                GROUP BY 1""",
            (*args, state["today"]),
        ).fetchall()
        stores = conn.execute(
            f"""SELECT DISTINCT p.store_id::text FROM purchases p
                WHERE p.user_id = %s AND p.store_id IS NOT NULL AND {_WHEN} >= %s::date - 90""",
            args,
        ).fetchall()
    return {
        "lines": [Line(brand_key(name), name, *rest) for name, *rest in lines],
        "checks": [Check(*row) for row in checks],
        "purchase_days": [(d, n) for d, n in days],
        "store_ids": [s for (s,) in stores],
    }
