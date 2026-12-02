"""smart_list_check against the real Postgres."""

from datetime import datetime

import psycopg
import pytest
from test_save_node import FakeS3, new_user
from test_smart_list_db import save  # saves a 6 × Leite integral receipt for a user

from common.db import DATABASE_URL
from workflow.extraction.nodes.save import node as save_node
from workflow.extraction.nodes.smart_list_check import node as check_node

pytestmark = pytest.mark.usefixtures("test_db")


def q(sql, *args):
    with psycopg.connect(DATABASE_URL) as conn:
        cur = conn.execute(sql, args)
        return cur.fetchall() if cur.description else None


def last_purchase(user_id):
    return q(
        "SELECT id FROM purchases WHERE user_id = %s ORDER BY created_at DESC LIMIT 1",
        user_id,
    )[0][0]


def test_receipt_checks_list_item_marks_line_and_replaces_nearby_checks(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    user_id = new_user()
    q(
        """INSERT INTO smart_list_items (user_id, key, name, typical_quantity, typical_unit, interval_days,
                                       last_bought_at, urgency)
         VALUES (%s, 'leite integral', 'Leite integral', 6, 'UN', 7, '2026-11-01', 1)""",
        user_id,
    )
    q(
        """INSERT INTO smart_list_checks (user_id, key, checked_at) VALUES
         (%s, 'leite integral', '2026-11-14 23:00+00'),  -- 1 day before: replaced
         (%s, 'leite integral', '2026-10-01 12:00+00')   -- far away: stays
         """,
        user_id,
        user_id,
    )
    save(user_id, datetime(2026, 11, 15, 10))

    check_node.node_smart_list_check(
        {"uuid": last_purchase(user_id), "user_id": user_id}
    )

    assert q(
        "SELECT smart_list_hit FROM purchase_items WHERE purchase_id = %s",
        last_purchase(user_id),
    ) == [(True,)]
    assert q("SELECT 1 FROM smart_list_items WHERE user_id = %s", user_id) == []
    assert [
        r[0].month
        for r in q(
            "SELECT checked_at FROM smart_list_checks WHERE user_id = %s", user_id
        )
    ] == [10]


def test_matches_an_unconfirmed_check_even_when_the_item_left_the_list(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    user_id = new_user()
    q(
        """INSERT INTO smart_list_checks (user_id, key, checked_at)
         VALUES (%s, 'leite integral', '2026-11-14 23:00+00')""",
        user_id,
    )
    save(user_id, datetime(2026, 11, 15, 10))
    check_node.node_smart_list_check(
        {"uuid": last_purchase(user_id), "user_id": user_id}
    )
    assert q(
        "SELECT smart_list_hit FROM purchase_items WHERE purchase_id = %s",
        last_purchase(user_id),
    ) == [(True,)]
    assert q("SELECT 1 FROM smart_list_checks WHERE user_id = %s", user_id) == []


def test_item_that_was_not_listed_is_not_marked(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    user_id = new_user()
    save(user_id, datetime(2026, 11, 15, 10))
    check_node.node_smart_list_check(
        {"uuid": last_purchase(user_id), "user_id": user_id}
    )
    assert q(
        "SELECT smart_list_hit FROM purchase_items WHERE purchase_id = %s",
        last_purchase(user_id),
    ) == [(False,)]


def test_errors_are_swallowed(monkeypatch):
    def down():
        raise psycopg.OperationalError("down")

    monkeypatch.setattr(check_node, "connect", down)
    assert check_node.node_smart_list_check({"uuid": "x", "user_id": "y"}) == {}


def test_an_old_check_does_not_star_receipts_forever(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    user_id = new_user()
    q(
        """INSERT INTO smart_list_checks (user_id, key, checked_at, dismissed)
         VALUES (%s, 'leite integral', '2026-10-01 12:00+00', true)""",
        user_id,
    )
    save(user_id, datetime(2026, 11, 15, 10))
    check_node.node_smart_list_check(
        {"uuid": last_purchase(user_id), "user_id": user_id}
    )
    assert q(
        "SELECT smart_list_hit FROM purchase_items WHERE purchase_id = %s",
        last_purchase(user_id),
    ) == [(False,)]
    assert len(q("SELECT 1 FROM smart_list_checks WHERE user_id = %s", user_id)) == 1


def test_replacement_window_counts_days_not_hours(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    user_id = new_user()
    # Bought on the 15th at 10:00. Checked on the 12th at 08:00 and on the 16th at 11:00 (Brasília):
    # both are inside "3 days before to 1 day after the purchase date".
    q(
        """INSERT INTO smart_list_checks (user_id, key, checked_at) VALUES
         (%s, 'leite integral', '2026-11-12 11:00+00'), (%s, 'leite integral', '2026-11-16 14:00+00')""",
        user_id,
        user_id,
    )
    save(user_id, datetime(2026, 11, 15, 10))
    check_node.node_smart_list_check(
        {"uuid": last_purchase(user_id), "user_id": user_id}
    )
    assert q("SELECT 1 FROM smart_list_checks WHERE user_id = %s", user_id) == []


def test_a_name_grouped_into_a_listed_item_is_checked_off(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    user_id = new_user()
    q(
        "INSERT INTO smart_list_names VALUES (%s, 'leite uht integral', 'leite integral', 'Leite integral')",
        user_id,
    )
    q(
        """INSERT INTO smart_list_items (user_id, key, name, typical_quantity, typical_unit, interval_days,
                                       last_bought_at, urgency)
         VALUES (%s, 'leite integral', 'Leite integral', 6, 'UN', 7, '2026-11-01', 1)""",
        user_id,
    )
    save(user_id, datetime(2026, 11, 15, 10), name="Leite UHT integral")
    check_node.node_smart_list_check(
        {"uuid": last_purchase(user_id), "user_id": user_id}
    )
    assert q(
        "SELECT smart_list_hit FROM purchase_items WHERE purchase_id = %s",
        last_purchase(user_id),
    ) == [(True,)]
    assert q("SELECT 1 FROM smart_list_items WHERE user_id = %s", user_id) == []


def test_a_reread_does_not_settle_the_list_again(monkeypatch):
    # The first read of this receipt already settled the list (its hits carry to the new purchase).
    # Settling again would eat today's list item and checks that belong to other purchases.
    monkeypatch.setattr(save_node, "s3", FakeS3())
    user_id = new_user()
    q(
        """INSERT INTO smart_list_items (user_id, key, name, typical_quantity, typical_unit, interval_days,
                                       last_bought_at, urgency)
         VALUES (%s, 'leite integral', 'Leite integral', 6, 'UN', 7, '2026-11-01', 1)""",
        user_id,
    )
    save(user_id, datetime(2026, 11, 15, 10))
    check_node.node_smart_list_check(
        {
            "uuid": last_purchase(user_id),
            "user_id": user_id,
            "replace_purchase_id": last_purchase(user_id),
        }
    )
    assert q("SELECT count(*) FROM smart_list_items WHERE user_id = %s", user_id) == [
        (1,)
    ]
    assert q(
        "SELECT smart_list_hit FROM purchase_items WHERE purchase_id = %s",
        last_purchase(user_id),
    ) == [(False,)]
