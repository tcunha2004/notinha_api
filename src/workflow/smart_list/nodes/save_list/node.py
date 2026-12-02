from psycopg.types.json import Jsonb

from common.db import connect
from workflow.smart_list.state import GraphState


def node_save_list(state: GraphState) -> dict:
    """Rewrites the user's list and flags the checks that no receipt followed ("Falta a nota")."""
    user_id, items = state["user_id"], state["items"]  # type: ignore[typeddict-item]
    # One transaction: the app sees yesterday's list or today's, never half of one.
    with connect() as conn:
        conn.execute(
            "DELETE FROM smart_list_items WHERE user_id = %s AND key <> ALL(%s::text[])",
            (user_id, [i.key for i in items]),
        )
        for i in items:
            # Upsert, not delete + insert: the id stays, so a check queued offline still finds it.
            # created_at marks the list generation (checks after it are on the list): a rewrite on the
            # same day keeps it, or a rewrite after a receipt would show a checked item unchecked and
            # a second check would count the purchase twice. A new day starts a fresh generation.
            conn.execute(
                """INSERT INTO smart_list_items (user_id, key, name, category, typical_quantity,
                       typical_unit, typical_amount, measure, interval_days, last_bought_at, urgency, prices)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (user_id, key) DO UPDATE SET
                       name = EXCLUDED.name, category = EXCLUDED.category,
                       typical_quantity = EXCLUDED.typical_quantity, typical_unit = EXCLUDED.typical_unit,
                       typical_amount = EXCLUDED.typical_amount, measure = EXCLUDED.measure,
                       interval_days = EXCLUDED.interval_days, last_bought_at = EXCLUDED.last_bought_at,
                       urgency = EXCLUDED.urgency, prices = EXCLUDED.prices,
                       created_at = CASE
                           WHEN (smart_list_items.created_at AT TIME ZONE 'America/Sao_Paulo')::date
                              = (now() AT TIME ZONE 'America/Sao_Paulo')::date
                           THEN smart_list_items.created_at ELSE now() END""",
                (
                    user_id,
                    i.key,
                    i.name,
                    i.category,
                    i.typical_quantity,
                    i.typical_unit,
                    i.forecast.typical_amount,
                    i.forecast.measure,
                    i.forecast.interval_days,
                    i.forecast.last,
                    i.urgency,
                    Jsonb(i.prices),
                ),
            )
        conn.execute(
            """UPDATE smart_list_checks c SET warned = true
               WHERE c.user_id = %s AND NOT c.dismissed
                 AND NOT EXISTS (SELECT 1 FROM purchases p
                                 WHERE p.user_id = c.user_id AND p.created_at > c.checked_at)""",
            (user_id,),
        )
    return {}
