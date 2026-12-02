"""Smart list graph against the real Postgres: history, list rewrite and the missing-receipt warning."""

from datetime import date, datetime, time, timedelta
from uuid import uuid4

import psycopg
import pytest
from test_save_node import (
    FakeS3,
    new_user,
    random_cnpj,
)

from api.smart_list.router import check_item, load_smart_list
from common.db import DATABASE_URL
from workflow.extraction.nodes.extract.models import (
    ExtractionOutput,
    Item,
    Product,
    Purchase,
    Store,
)
from workflow.extraction.nodes.save import node as save_node
from workflow.extraction.state import MediaType, SaveStatus
from workflow.smart_list.graph import Graph
from workflow.smart_list.nodes.group_names import node as group_node
from workflow.smart_list.nodes.load_history.node import node_load_history
from workflow.smart_list.run import brasilia_today, user_ids

pytestmark = pytest.mark.usefixtures("test_db")

TODAY = date(2026, 11, 15)
CNPJ = random_cnpj()


@pytest.fixture(autouse=True)
def no_llm(monkeypatch):
    """Every name is its own item, without the LLM."""
    monkeypatch.setattr(group_node, "group", lambda names, items: {n: n for n in names})


def save(user_id, when, total=30.0, name="Leite integral"):
    milk = Item(
        raw_description="LEITE ITAMBE 1L",
        quantity=6,
        unit="UN",
        unit_price=5,
        total_amount=total,
        category="LATICÍNIOS",
        product=Product(
            name=name, brand="Itambé", package_size=1000, package_unit="ml"
        ),
    )
    data = ExtractionOutput(
        store=Store(name="Mercado", id=CNPJ, address="Rua A"),
        purchase=Purchase(total_amount=total, purchased_at=when),
        items=[milk],
    )
    save_node.node_save(
        {
            "uuid": uuid4(),
            "user_id": user_id,
            "image": b"i",
            "media_type": MediaType.JPG,
            "data": data,
            "save_status": SaveStatus.OK,
        }
    )


def rows(sql, *args):
    with psycopg.connect(DATABASE_URL) as conn:
        return conn.execute(sql, args).fetchall()


def test_run_writes_the_list_and_flags_checks_without_receipt(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    user_id = new_user()
    save(user_id, datetime(2026, 11, 1, 10))
    save(user_id, datetime(2026, 11, 8, 10))
    save(user_id, None)  # unreadable date: counts on its upload day (Review Focus 1)
    # The third purchase is "today" by upload time; move it to Nov 15 so the test is deterministic.
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute(
            """UPDATE purchases SET created_at = '2026-11-15 13:00+00'
                        WHERE user_id = %s AND purchased_at IS NULL""",
            (user_id,),
        )
        # After every purchase's upload time (created_at = now): no receipt came after it.
        conn.execute(
            """INSERT INTO smart_list_checks (user_id, key, checked_at, amount, measure)
                        VALUES (%s, 'cafe', now() + interval '1 hour', 500, 'g')""",
            (user_id,),
        )

    Graph().compiler.invoke({"user_id": user_id, "today": TODAY})

    [(item_id, key, name, typical, last, prices)] = rows(
        """SELECT id, key, name, typical_quantity::float8, last_bought_at, prices
           FROM smart_list_items WHERE user_id = %s""",
        user_id,
    )
    assert (key, name, typical, last) == ("leite integral", "Leite integral", 6, TODAY)
    assert list(prices.values()) == [30.0]
    # No receipt was sent after the check: the run flags it.
    assert rows("SELECT warned FROM smart_list_checks WHERE user_id = %s", user_id) == [
        (True,)
    ]

    # Running again rewrites, never duplicates, and keeps the id: a check queued offline
    # on the phone still finds its item after the daily run.
    Graph().compiler.invoke({"user_id": user_id, "today": TODAY})
    assert rows("SELECT id FROM smart_list_items WHERE user_id = %s", user_id) == [
        (item_id,)
    ]


def test_run_drops_items_that_are_no_longer_due():
    user_id = new_user()
    rows(
        """INSERT INTO smart_list_items (user_id, key, name, typical_quantity, typical_unit,
                interval_days, last_bought_at, urgency)
            VALUES (%s, 'cafe', 'Café', 1, 'UN', 7, '2026-11-01', 1) RETURNING id""",
        user_id,
    )

    Graph().compiler.invoke({"user_id": user_id, "today": TODAY})

    assert rows("SELECT 1 FROM smart_list_items WHERE user_id = %s", user_id) == []


def test_history_ignores_checks_older_than_a_year():
    user_id = new_user()
    rows(
        """INSERT INTO smart_list_checks (user_id, key, checked_at) VALUES
            (%s, 'cafe', '2025-10-01 12:00+00'), (%s, 'cafe', '2026-11-01 12:00+00') RETURNING id""",
        user_id,
        user_id,
    )
    checks = node_load_history({"user_id": user_id, "today": TODAY})["checks"]
    assert [c.at.date() for c in checks] == [date(2026, 11, 1)]


def test_daily_run_includes_a_user_who_deleted_every_receipt():
    user_id = new_user()
    rows(
        """INSERT INTO smart_list_items (user_id, key, name, typical_quantity, typical_unit,
                interval_days, last_bought_at, urgency)
            VALUES (%s, 'cafe', 'Café', 1, 'UN', 7, '2026-11-01', 1) RETURNING id""",
        user_id,
    )
    assert user_id in [str(u) for u in user_ids()]


def test_history_counts_receipt_lines_per_day():
    user_id = new_user()
    for when, n in (("2026-11-01 10:00", 5), ("2026-11-03 10:00", 1)):
        [(purchase_id,)] = rows(
            """INSERT INTO purchases (user_id, purchased_at, s3_object_key, status)
                                   VALUES (%s, %s, 'k', 'ok') RETURNING id""",
            user_id,
            when,
        )
        for _ in range(n):
            rows(
                "INSERT INTO purchase_items (purchase_id, raw_description) VALUES (%s, 'X') RETURNING id",
                purchase_id,
            )
    days = node_load_history({"user_id": user_id, "today": TODAY})["purchase_days"]
    assert sorted(days) == [(date(2026, 11, 1), 5), (date(2026, 11, 3), 1)]


def test_names_of_the_same_item_are_one_list_entry(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    user_id = new_user()
    rows(
        """INSERT INTO smart_list_names VALUES (%s, 'leite uht integral', 'leite integral', 'Leite integral')
            RETURNING user_id""",
        user_id,
    )
    save(user_id, datetime(2026, 11, 1, 10))
    save(user_id, datetime(2026, 11, 8, 10), name="Leite UHT integral")
    save(user_id, datetime(2026, 11, 15, 10))
    Graph().compiler.invoke({"user_id": user_id, "today": TODAY})
    assert rows(
        "SELECT key, name FROM smart_list_items WHERE user_id = %s", user_id
    ) == [("leite integral", "Leite integral")]


def test_history_ignores_receipts_dated_in_the_future():
    # A misread date must not push the next shopping trip (and the whole horizon) into next year.
    user_id = new_user()
    rows(
        """INSERT INTO purchases (user_id, purchased_at, s3_object_key, status)
            VALUES (%s, '2027-09-01 10:00', 'k', 'ok') RETURNING id""",
        user_id,
    )
    assert (
        node_load_history({"user_id": user_id, "today": TODAY})["purchase_days"] == []
    )


def frequent_item_user():
    """A user whose milk (every 2 days) is due again long before the next shopping trip (every 7),
    so it stays on the list even right after being checked off."""
    user_id = new_user()
    today = brasilia_today()
    for ago in (14, 7):  # big shopping trips: 5 lines each
        [(purchase_id,)] = rows(
            """INSERT INTO purchases (user_id, purchased_at, s3_object_key, status)
               VALUES (%s, %s, 'k', 'ok') RETURNING id""",
            user_id,
            datetime.combine(today - timedelta(ago), time(10)),
        )
        for _ in range(5):
            rows(
                "INSERT INTO purchase_items (purchase_id, raw_description) VALUES (%s, 'X') RETURNING id",
                purchase_id,
            )
    for ago in (5, 3, 1):
        save(user_id, datetime.combine(today - timedelta(ago), time(10)))
    return user_id


def rewrite(user_id):
    Graph().compiler.invoke({"user_id": user_id, "today": brasilia_today()})


def test_checked_item_stays_checked_when_the_list_is_rewritten_the_same_day(
    monkeypatch,
):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    user_id = frequent_item_user()
    rewrite(user_id)
    [item] = load_smart_list(user_id)["items"]
    assert not item["checked"]

    check_item(item["id"], user_id)
    rewrite(user_id)  # e.g. the refresh that runs after a receipt upload

    [item] = load_smart_list(user_id)[
        "items"
    ]  # still on the list: it is due before the next trip
    assert item["checked"]
    check_item(item["id"], user_id)  # the app resends a check made offline
    assert rows("SELECT 1 FROM smart_list_checks WHERE user_id = %s", user_id) == [(1,)]


def test_checked_item_starts_a_new_list_the_next_day(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    user_id = frequent_item_user()
    rewrite(user_id)
    [item] = load_smart_list(user_id)["items"]
    # The list and the check are from yesterday.
    rows(
        "UPDATE smart_list_items SET created_at = now() - interval '1 day 1 hour' WHERE user_id = %s RETURNING id",
        user_id,
    )
    rows(
        """INSERT INTO smart_list_checks (user_id, key, checked_at)
           VALUES (%s, 'leite integral', now() - interval '1 day') RETURNING id""",
        user_id,
    )

    rewrite(user_id)

    [item] = load_smart_list(user_id)["items"]
    assert not item["checked"]
    check_item(item["id"], user_id)  # a new day: buying it again is a new purchase
    assert load_smart_list(user_id)["items"][0]["checked"]
