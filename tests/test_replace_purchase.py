"""Re-reading a receipt replaces the purchase (save node, real Postgres): the old one goes away in the
same transaction that stores the new one, and stays untouched whenever the new read doesn't succeed."""

import logging
from contextlib import contextmanager
from datetime import datetime
from uuid import uuid4

import psycopg
import pytest
from test_save_node import DATA, FakeS3, new_user, row, state

from api.invoice.router import owns_purchase
from common.db import DATABASE_URL
from workflow.extraction.nodes.extract.models import Item, Product, Purchase
from workflow.extraction.nodes.save import node as save_node

pytestmark = pytest.mark.usefixtures("test_db")


def at(hour):
    """DATA as a receipt of another time of the same day (another receipt of the same store)."""
    return DATA.model_copy(
        update={
            "purchase": Purchase(
                total_amount=12.9,
                payment_method="PIX",
                purchased_at=datetime(2025, 3, 15, hour),
            )
        }
    )


def saved(user_id, data=DATA):
    s = state(user_id)
    s["data"] = data
    save_node.node_save(s)
    return s


def reread(user_id, old, data=DATA):
    s = state(user_id) | {"replace_purchase_id": old["uuid"]}
    s["data"] = data
    return s


def run(sql, *args):
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute(sql, args)


def count(sql, *args):
    return row(sql, *args)[0]  # type: ignore[index]


@pytest.fixture
def s3(monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr(save_node, "s3", fake)
    return fake


def test_rereading_the_same_receipt_replaces_the_purchase_keeping_its_id(s3):
    user_id = new_user()
    old = saved(user_id)
    new = reread(user_id, old)
    assert save_node.node_save(new) == {"purchase_id": old["uuid"]}

    assert count("SELECT count(*) FROM purchases WHERE id = %s", old["uuid"]) == 1
    assert count("SELECT count(*) FROM purchases WHERE id = %s", new["uuid"]) == 0
    assert count("SELECT count(*) FROM purchases WHERE user_id = %s", user_id) == 1
    # The old lines went with the delete (cascade); only the new read's lines remain, under the same id.
    assert count("SELECT count(*) FROM purchase_items") == 2
    assert (
        count("SELECT count(*) FROM purchase_items WHERE purchase_id = %s", old["uuid"])
        == 2
    )
    # The photo is named after the upload, not the purchase: the old one is removed after the commit.
    assert s3.keys == [f"{user_id}/{new['uuid']}.jpg"]
    assert row("SELECT s3_object_key FROM purchases WHERE id = %s", old["uuid"]) == (
        f"{user_id}/{new['uuid']}.jpg",
    )


def test_a_replace_keeps_the_smart_list_hits_of_the_old_lines(s3):
    # The old purchase already settled "Leite" on the list (the list item and check are gone), so the
    # new one must not lose that mark; a line that was never a hit stays one.
    def line(name):
        return Item(
            raw_description=name.upper(),
            quantity=1,
            unit="UN",
            unit_price=5,
            total_amount=5,
            product=Product(name=name),
        )

    data = DATA.model_copy(update={"items": [line("Leite"), line("Arroz")]})
    user_id = new_user()
    old = saved(user_id, data)
    run(
        "UPDATE purchase_items SET smart_list_hit = true WHERE purchase_id = %s AND raw_description = 'LEITE'",
        old["uuid"],
    )
    new = reread(user_id, old, data)
    save_node.node_save(new)
    with psycopg.connect(DATABASE_URL) as conn:
        hits = dict(
            conn.execute(
                "SELECT raw_description, smart_list_hit FROM purchase_items WHERE purchase_id = %s",
                (old["uuid"],),
            ).fetchall()
        )
    assert hits == {"LEITE": True, "ARROZ": False}


def test_another_users_purchase_is_never_replaced(s3):
    owner, other = new_user(), new_user()
    theirs = saved(owner)
    mine = reread(other, theirs)
    save_node.node_save(mine)  # saved as a plain new purchase of `other`
    assert count("SELECT count(*) FROM purchases WHERE id = %s", theirs["uuid"]) == 1
    assert count("SELECT count(*) FROM purchases WHERE id = %s", mine["uuid"]) == 1
    assert f"{owner}/{theirs['uuid']}.jpg" in s3.keys  # their photo stays


def test_a_duplicate_of_another_purchase_keeps_the_old_one(s3):
    user_id = new_user()
    other = saved(user_id, at(10))
    old = saved(user_id, at(18))
    before = list(s3.keys)
    # The new photo is the 10:00 receipt, which the user already has as another purchase.
    with pytest.raises(save_node.DuplicatePurchase) as e:
        save_node.node_save(reread(user_id, old, at(10)))
    assert e.value.purchase_id == other["uuid"]
    assert count("SELECT count(*) FROM purchases WHERE id = %s", old["uuid"]) == 1
    assert (
        count("SELECT count(*) FROM purchase_items WHERE purchase_id = %s", old["uuid"])
        == 2
    )
    assert s3.keys == before  # nothing uploaded, nothing removed


def test_a_failed_upload_keeps_the_old_purchase(s3):
    user_id = new_user()
    old = saved(user_id)
    s3.fail = True
    with pytest.raises(RuntimeError):
        save_node.node_save(reread(user_id, old))
    assert count("SELECT count(*) FROM purchases WHERE id = %s", old["uuid"]) == 1
    assert (
        count("SELECT count(*) FROM purchase_items WHERE purchase_id = %s", old["uuid"])
        == 2
    )
    assert s3.keys == [f"{user_id}/{old['uuid']}.jpg"]


@pytest.mark.parametrize("when", ["before", "during"])
def test_a_cancel_keeps_the_old_purchase(s3, when):
    user_id = new_user()
    old = saved(user_id)
    uploaded = []
    put = s3.put_object
    s3.put_object = lambda **kw: (put(**kw), uploaded.append(1))  # type: ignore[method-assign]
    cancelled = (lambda: True) if when == "before" else (lambda: bool(uploaded))
    new = reread(user_id, old) | {"is_cancelled": cancelled}
    with pytest.raises(save_node.UploadCancelled):
        save_node.node_save(new)
    assert count("SELECT count(*) FROM purchases WHERE id = %s", old["uuid"]) == 1
    assert count("SELECT count(*) FROM purchases WHERE id = %s", new["uuid"]) == 0
    assert s3.keys == [
        f"{user_id}/{old['uuid']}.jpg"
    ]  # the new photo is gone, the old one stays


def test_the_old_photo_is_removed_only_after_the_commit(s3):
    # If the old image went first, a failing commit would leave a live purchase without its photo.
    user_id = new_user()
    old = saved(user_id)
    seen = []
    delete = s3.delete_object

    def spy(**kw):
        seen.append(
            count(
                "SELECT count(*) FROM purchases WHERE s3_object_key = %s",
                f"{user_id}/{old['uuid']}.jpg",
            )
        )
        delete(**kw)

    s3.delete_object = spy  # type: ignore[method-assign]
    save_node.node_save(reread(user_id, old))
    assert seen == [
        0
    ]  # seen from another connection: the replace was already committed


def test_failing_to_remove_the_old_photo_does_not_fail_the_replace(s3, caplog):
    user_id = new_user()
    old = saved(user_id)

    def boom(**kw):
        raise RuntimeError("S3 down")

    s3.delete_object = boom  # type: ignore[method-assign]
    new = reread(user_id, old)
    with caplog.at_level(logging.WARNING):
        save_node.node_save(new)
    assert count("SELECT count(*) FROM purchases WHERE id = %s", old["uuid"]) == 1
    assert count("SELECT count(*) FROM purchases WHERE id = %s", new["uuid"]) == 0
    assert "photo" in caplog.text


def test_replacing_a_purchase_that_is_already_gone_saves_a_new_one(s3):
    user_id = new_user()
    gone = reread(user_id, {"uuid": uuid4()})
    save_node.node_save(gone)
    assert count("SELECT count(*) FROM purchases WHERE id = %s", gone["uuid"]) == 1


def test_a_conflict_that_vanishes_before_being_read_saves_the_receipt(s3, monkeypatch):
    # Another request deletes the conflicting purchase between our INSERT ... ON CONFLICT and the
    # SELECT that names it: the receipt is free now, so it is saved instead of crashing.
    user_id = new_user()
    other = saved(user_id)
    fired = []
    real_connect = save_node.connect

    class Racing:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, sql, *args):
            if sql.lstrip().startswith("SELECT id FROM purchases") and not fired:
                fired.append(1)
                run("DELETE FROM purchases WHERE id = %s", other["uuid"])
            return self.conn.execute(sql, *args)

    @contextmanager
    def connect():
        with real_connect() as conn:
            yield Racing(conn)

    monkeypatch.setattr(save_node, "connect", connect)
    again = state(user_id)
    save_node.node_save(again)
    assert fired
    assert count("SELECT count(*) FROM purchases WHERE id = %s", again["uuid"]) == 1


def test_owns_purchase_is_true_only_for_the_owner(s3):
    owner = new_user()
    p = saved(owner)
    assert owns_purchase(owner, p["uuid"])
    assert not owns_purchase(new_user(), p["uuid"])
    assert not owns_purchase(owner, uuid4())


def test_the_new_purchase_keeps_the_creation_time_of_the_replaced_one(s3):
    # created_at stands in for the date of a receipt whose date wasn't read, and orders the "Falta a
    # nota" warnings: a re-read must not make an old purchase look new.
    user_id = new_user()
    old = saved(user_id)
    run(
        "UPDATE purchases SET created_at = '2026-11-01 12:00+00' WHERE id = %s",
        old["uuid"],
    )
    new = reread(user_id, old)
    save_node.node_save(new)
    (created,) = row("SELECT created_at FROM purchases WHERE id = %s", old["uuid"])  # type: ignore[misc]
    assert created.isoformat() == "2026-11-01T12:00:00+00:00"


def test_a_plain_save_reports_its_own_id(s3):
    s = state(new_user())
    assert save_node.node_save(s) == {"purchase_id": s["uuid"]}


def test_replacing_a_purchase_that_is_already_gone_reports_the_new_id(s3):
    gone = reread(new_user(), {"uuid": uuid4()})
    assert save_node.node_save(gone) == {"purchase_id": gone["uuid"]}


def test_resending_twice_keeps_the_id_and_only_the_latest_photo(s3):
    user_id = new_user()
    old = saved(user_id)
    first = reread(user_id, old)
    save_node.node_save(first)
    second = reread(user_id, old)
    assert save_node.node_save(second) == {"purchase_id": old["uuid"]}
    assert count("SELECT count(*) FROM purchases WHERE user_id = %s", user_id) == 1
    assert s3.keys == [f"{user_id}/{second['uuid']}.jpg"]
