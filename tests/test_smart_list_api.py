"""Smart list routes against the real Postgres."""

import threading
from datetime import datetime, timedelta

import psycopg
import pytest
from test_save_node import FakeS3, new_user, random_cnpj
from test_smart_list_db import save  # 6 × Leite integral receipt

from common.db import DATABASE_URL
from workflow.extraction.nodes.save import node as save_node

pytestmark = pytest.mark.usefixtures("test_db")


def q(sql, *args):
    with psycopg.connect(DATABASE_URL) as conn:
        cur = conn.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture
def logged(client, redis_client, monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    user_id = new_user()
    redis_client.set("session:abc", user_id)
    client.cookies.set("session", "abc")
    return client, user_id


def add_store(user_id, name="Assaí"):
    store = q(
        "INSERT INTO stores (user_id, cnpj, name) VALUES (%s, %s, %s) RETURNING id",
        user_id,
        random_cnpj(),
        name,
    )[0][0]
    q(
        """INSERT INTO purchases (user_id, store_id, purchased_at, s3_object_key, status)
         VALUES (%s, %s, now(), 'k', 'ok')""",
        user_id,
        store,
    )
    return str(store)


def add_item(user_id, key="leite integral"):
    store = add_store(user_id)
    item = q(
        """INSERT INTO smart_list_items (user_id, key, name, category, typical_quantity, typical_unit,
                    typical_amount, measure, interval_days, last_bought_at, urgency, prices)
                VALUES (%s, %s, 'Leite integral', 'LATICÍNIOS', 6, 'UN', 6000, 'ml', 7, current_date - 9, 1.2,
                        jsonb_build_object(%s::text, 33.0))
                RETURNING id""",
        user_id,
        key,
        store,
    )[0][0]
    return str(item), store


def test_get_list_with_store_totals(logged):
    client, user_id = logged
    item_id, store_id = add_item(user_id)
    add_store(user_id, "Farmácia")  # no price for anything: never shown as R$ 0
    body = client.get("/smart_list").json()
    assert [i["id"] for i in body["items"]] == [item_id]
    assert (
        body["items"][0]["checked"] is False and body["items"][0]["interval_days"] == 7
    )
    assert "prices" not in body["items"][0]
    assert body["stores"] == [
        {"id": store_id, "name": "Assaí", "logo": None, "total": 33.0, "covered": 1}
    ]
    assert (body["saving"], body["warning"]) == (None, None)


def test_list_says_whether_a_refresh_is_running(logged, redis_client):
    client, user_id = logged
    assert client.get("/smart_list").json()["refreshing"] is False
    redis_client.set(f"smart_list_refreshing:{user_id}", 1)
    assert client.get("/smart_list").json()["refreshing"] is True
    redis_client.set("smart_list_refreshing:someone-else", 1)
    redis_client.delete(f"smart_list_refreshing:{user_id}")
    assert client.get("/smart_list").json()["refreshing"] is False


def test_check_is_idempotent_and_uncheck_removes_it(logged):
    client, user_id = logged
    item_id, _ = add_item(user_id)
    url = f"/smart_list/items/{item_id}/check"
    assert client.post(url).status_code == 204
    assert client.post(url).status_code == 204  # offline replay (Review Focus 4)
    assert q(
        "SELECT amount::float8, measure FROM smart_list_checks WHERE user_id = %s",
        user_id,
    ) == [(6000.0, "ml")]
    assert client.get("/smart_list").json()["items"][0]["checked"] is True
    assert client.delete(url).status_code == 204
    assert q("SELECT 1 FROM smart_list_checks WHERE user_id = %s", user_id) == []


def test_other_users_item_is_404(logged):
    client, _ = logged
    item_id, _ = add_item(new_user())
    assert client.post(f"/smart_list/items/{item_id}/check").status_code == 404
    assert client.delete(f"/smart_list/items/{item_id}/check").status_code == 404


def test_warning_until_dismissed_or_receipt(logged):
    client, user_id = logged
    q(
        """INSERT INTO smart_list_checks (user_id, key, checked_at, warned)
         VALUES (%s, 'cafe', now() + interval '1 hour', true)""",
        user_id,
    )  # after every purchase
    assert client.get("/smart_list").json()["warning"]["count"] == 1
    assert client.post("/smart_list/warning/dismiss").status_code == 204
    assert client.get("/smart_list").json()["warning"] is None


def test_warning_goes_away_when_a_receipt_is_sent(logged):
    client, user_id = logged
    q(
        """INSERT INTO smart_list_checks (user_id, key, checked_at, warned)
         VALUES (%s, 'cafe', now() - interval '1 hour', true)""",
        user_id,
    )
    add_store(user_id)  # a purchase uploaded after the check
    assert client.get("/smart_list").json()["warning"] is None


def test_progress_counts_distinct_days_of_the_most_bought_item(logged):
    client, user_id = logged
    assert client.get("/smart_list").json()["progress"] == 0
    recent = datetime.now().replace(
        hour=10, minute=0, second=0, microsecond=0
    ) - timedelta(days=10)
    save(user_id, recent)
    save(user_id, recent + timedelta(hours=1))  # same day: still 1
    save(user_id, recent + timedelta(days=3))
    assert client.get("/smart_list").json()["progress"] == 2


def test_progress_counts_names_of_the_same_item_together(logged):
    client, user_id = logged
    q(
        "INSERT INTO smart_list_names VALUES (%s, 'leite uht integral', 'leite integral', 'Leite integral')",
        user_id,
    )
    recent = datetime.now().replace(
        hour=10, minute=0, second=0, microsecond=0
    ) - timedelta(days=10)
    save(user_id, recent)
    save(user_id, recent + timedelta(days=3), name="Leite UHT integral")
    assert client.get("/smart_list").json()["progress"] == 2


def test_requires_login(client):
    assert client.get("/smart_list").status_code == 401


def test_two_check_requests_at_the_same_time_make_one_check(logged):
    client, user_id = logged
    item_id, _ = add_item(user_id)
    with psycopg.connect(
        DATABASE_URL
    ) as other:  # the first request, still not committed
        other.execute(
            "SELECT 1 FROM smart_list_items WHERE id = %s FOR UPDATE", (item_id,)
        )
        other.execute(
            "INSERT INTO smart_list_checks (user_id, key) VALUES (%s, 'leite integral')",
            (user_id,),
        )
        second = threading.Thread(
            target=client.post, args=(f"/smart_list/items/{item_id}/check",)
        )
        second.start()
        second.join(timeout=1)  # it has to wait for the first one
    second.join(timeout=5)
    assert len(q("SELECT 1 FROM smart_list_checks WHERE user_id = %s", user_id)) == 1
