"""The list item of each product name (see nodes/group_names)."""

import psycopg
from psycopg.rows import tuple_row


def item_keys(conn: psycopg.Connection, user_id: str) -> dict[str, str]:
    """{name_key: item_key} of the user. A name never grouped is its own item: use keys.get(k, k)."""
    with conn.cursor(
        row_factory=tuple_row
    ) as cur:  # also works on a dict_row connection
        cur.execute(
            "SELECT name_key, item_key FROM smart_list_names WHERE user_id = %s",
            (user_id,),
        )
        return dict(cur.fetchall())
