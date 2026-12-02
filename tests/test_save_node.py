"""Postgres-backed tests: the save node and the login's user upsert (real SQL)."""

import threading
import time
from datetime import datetime
from uuid import UUID, uuid4

import psycopg
import pytest

from api.auth.auth import (  # bound before conftest's in-memory patch
    load_user,
    upsert_user,
)
from common.db import DATABASE_URL
from workflow.extraction.nodes.extract.models import (
    ExtractionOutput,
    Item,
    Product,
    Purchase,
    Store,
    format_cnpj,
)
from workflow.extraction.nodes.lookup.node import cached_products, gtin_key
from workflow.extraction.nodes.save import node as save_node
from workflow.extraction.nodes.save.node import brand_key, upsert_brand, upsert_product
from workflow.extraction.state import GraphState, MediaType, SaveStatus

pytestmark = pytest.mark.usefixtures("test_db")


def random_cnpj() -> str:
    """A fresh valid CNPJ per run: exactly one of the 100 possible check-digit suffixes passes."""
    base = f"{uuid4().int % 10**12:012}"
    return next(c for i in range(100) if format_cnpj(c := f"{base}{i:02}"))


DATA = ExtractionOutput(
    store=Store(name="Mercado", id=random_cnpj(), address="Rua A"),
    purchase=Purchase(
        total_amount=12.9,
        payment_method="PIX",
        purchased_at=datetime(2025, 3, 15, 14, 32),
    ),
    items=[
        Item(
            raw_description="ARROZ",
            quantity=2,
            unit="UN",
            unit_price=3.5,
            total_amount=7,
            category="MERCEARIA",
        ),
        Item(raw_description="BANANA", quantity=0.535, unit="KG", total_amount=5.9),
    ],
)


class FakeS3:
    def __init__(self, fail=False):
        self.fail, self.keys = fail, []

    def put_object(self, **kw):
        if self.fail:
            raise RuntimeError("S3 down")
        self.keys.append(kw["Key"])

    def delete_object(self, **kw):
        self.keys.remove(kw["Key"])


def new_user():
    sub = f"sub-{uuid4()}"
    return upsert_user(
        {"sub": sub, "email": f"{sub}@test.com", "name": "Ana", "picture": "p.png"}
    )


def state(user_id, status=SaveStatus.OK) -> GraphState:
    return {
        "uuid": uuid4(),
        "user_id": user_id,
        "image": b"img",
        "media_type": MediaType.JPG,
        "data": DATA,
        "save_status": status,
    }


def row(sql, *args):
    with psycopg.connect(DATABASE_URL) as conn:
        return conn.execute(sql, args).fetchone()


def test_upsert_user_creates_once_and_refreshes_profile():
    claims = {
        "sub": f"sub-{uuid4()}",
        "email": "a@test.com",
        "name": "Ana",
        "picture": "p.png",
    }
    user_id = upsert_user(claims)
    again = upsert_user({**claims, "email": "new@test.com", "name": "Ana S."})
    assert again == user_id  # same Google account = same user, even with a new email
    assert load_user(user_id) == {
        "email": "new@test.com",
        "name": "Ana S.",
        "picture": "p.png",
    }


def test_saves_purchase_items_and_image(monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(save_node, "s3", s3)
    user_id = new_user()
    s = state(user_id)
    s["store_logo"] = "https://x.com/logo.png"
    save_node.node_save(s)

    store_id, total, status, key = row(  # type: ignore
        "SELECT store_id, total_amount, status, s3_object_key FROM purchases WHERE id = %s",
        s["uuid"],
    )
    assert (str(total), status) == ("12.9", "ok")
    assert s3.keys == [key] == [f"{user_id}/{s['uuid']}.jpg"]
    with psycopg.connect(DATABASE_URL) as conn:
        categories = conn.execute(
            "SELECT category FROM purchase_items WHERE purchase_id = %s ORDER BY position",
            (s["uuid"],),
        ).fetchall()
    assert categories == [("MERCEARIA",), (None,)]

    # Same store, another time: store reused, not duplicated.
    later = DATA.model_copy(
        update={
            "purchase": DATA.purchase.model_copy(  # type: ignore[union-attr]
                update={"purchased_at": datetime(2025, 3, 15, 18, 0)}
            )
        }
    )
    s2 = state(user_id, SaveStatus.REVIEW)
    s2["data"] = later
    save_node.node_save(s2)
    assert row("SELECT store_id, status FROM purchases WHERE id = %s", s2["uuid"]) == (
        store_id,
        "needs_review",
    )
    # No logo on the second save (already known): the saved one is kept.
    assert row("SELECT logo FROM stores WHERE id = %s", store_id) == (
        "https://x.com/logo.png",
    )


def test_same_store_date_and_time_is_refused_before_any_insert(monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(save_node, "s3", s3)
    user_id = new_user()
    first = state(user_id)
    save_node.node_save(first)

    again = state(user_id)
    with pytest.raises(save_node.DuplicatePurchase) as e:
        save_node.node_save(again)
    assert e.value.purchase_id == first["uuid"]
    assert row("SELECT count(*) FROM purchases WHERE id = %s", again["uuid"]) == (0,)
    assert len(s3.keys) == 1  # the second photo was removed

    # Another user with the same receipt is not a duplicate.
    save_node.node_save(state(new_user()))


def test_concurrent_saves_of_the_same_receipt_make_one_purchase(monkeypatch):
    """The duplicate check can't be a SELECT: both saves would pass it before either commits."""

    s3 = FakeS3()
    monkeypatch.setattr(save_node, "s3", s3)
    remembered = save_node.remembered_category

    def slow_remembered(*args):
        # Keeps the first transaction open (after its purchase insert) while the second one runs.
        time.sleep(0.25)
        return remembered(*args)

    monkeypatch.setattr(save_node, "remembered_category", slow_remembered)
    user_id = new_user()
    states = [state(user_id), state(user_id)]
    results = []

    def save(s):
        try:
            save_node.node_save(s)
            results.append(None)
        except save_node.DuplicatePurchase as e:
            results.append(e)

    threads = [threading.Thread(target=save, args=(s,)) for s in states]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    saved = [
        s for s in states if row("SELECT 1 FROM purchases WHERE id = %s", s["uuid"])
    ]
    assert len(saved) == 1
    (duplicate,) = [r for r in results if r]
    assert duplicate.purchase_id == saved[0]["uuid"]
    assert s3.keys == [f"{user_id}/{saved[0]['uuid']}.jpg"]  # no orphan image


def test_purchases_without_store_or_date_are_never_duplicates(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    user_id = new_user()
    for _ in range(2):  # a partial extraction (needs_review): can't tell if it repeats
        s = state(user_id, SaveStatus.REVIEW)
        s["data"] = DATA.model_copy(update={"store": None})
        save_node.node_save(s)
    assert row("SELECT count(*) FROM purchases WHERE user_id = %s", user_id) == (2,)


def test_links_items_to_products(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    user_id = new_user()
    name = f"Arroz {uuid4()}"  # unique per run: the products table outlives the tests
    store_a, store_b = random_cnpj(), random_cnpj()

    def save(cnpj, hour, product_name, code, brand="Tio João"):
        s = state(user_id)
        s["data"] = DATA.model_copy(
            update={
                "store": Store(name="Mercado", id=cnpj),
                "purchase": Purchase(purchased_at=datetime(2025, 3, 15, hour)),
                "items": [
                    Item(
                        raw_description="ARROZ TIO JOAO 5KG",
                        code=code,
                        product=Product(
                            name=product_name,
                            brand=brand,
                            package_size=5000,
                            package_unit="g",
                        ),
                    ),
                    Item(
                        raw_description="XPTO", code="999"
                    ),  # LLM couldn't interpret it
                ],
            }
        )
        save_node.node_save(s)
        with psycopg.connect(DATABASE_URL) as conn:
            return [
                r[0]
                for r in conn.execute(
                    "SELECT product_id FROM purchase_items WHERE purchase_id = %s ORDER BY position",
                    (s["uuid"],),
                )
            ]

    product_id, no_product = save(store_a, 10, name, code="001")
    assert product_id is not None and no_product is None

    # Same store + code wins, even with a different name from the LLM.
    assert save(store_a, 11, f"{name} branco", code="001") == [product_id, None]
    # Another store, unknown code: found by name + brand + size + unit.
    assert save(store_b, 12, name, code="777") == [product_id, None]
    # Casing doesn't matter, and the first saved casing is kept.
    assert save(store_b, 13, name.upper(), code="888", brand="TIO JOÃO") == [
        product_id,
        None,
    ]

    assert row("SELECT count(*) FROM products WHERE name ILIKE %s", f"{name}%") == (1,)
    assert row(
        "SELECT p.name, b.name FROM products p JOIN brands b ON b.id = p.brand_id WHERE p.id = %s",
        product_id,
    ) == (name, "Tio João")


def test_a_users_rename_follows_the_code_only_for_them(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    cnpj, name = random_cnpj(), f"Feijão {uuid4()}"

    def save(user_id, hour):
        s = state(user_id)
        s["data"] = DATA.model_copy(
            update={
                "store": Store(name="Mercado", id=cnpj),
                "purchase": Purchase(purchased_at=datetime(2025, 3, 15, hour)),
                "items": [
                    Item(
                        raw_description="FEIJAO", code="001", product=Product(name=name)
                    )
                ],
            }
        )
        save_node.node_save(s)
        return row(
            "SELECT id, product_id FROM purchase_items WHERE purchase_id = %s",
            s["uuid"],
        )

    ana, bia = new_user(), new_user()
    item_id, product_id = save(ana, 10)  # type: ignore[misc]

    # Ana renames her item (what PATCH /items does): it now points to another product.
    with psycopg.connect(DATABASE_URL) as conn:
        renamed = save_node.upsert_product(
            conn, ana, f"{name} da vovó", None, None, None
        )
        conn.execute(
            "UPDATE purchase_items SET product_id = %s WHERE id = %s",
            (renamed, item_id),
        )

    assert save(ana, 11)[1] == renamed  # type: ignore[index]  # her next receipt follows her rename
    bia_product = save(bia, 11)[1]  # type: ignore[index]  # Bia gets the LLM's product...
    assert bia_product != product_id  # ...her own copy, not Ana's row
    assert row("SELECT name, user_id FROM products WHERE id = %s", bia_product) == (
        name,
        UUID(bia),
    )


def test_a_users_category_fix_follows_the_product_only_for_them(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    name = f"Sorvete {uuid4()}"  # unique per run: the products table outlives the tests

    def save(user_id, hour, category):
        s = state(user_id)
        s["data"] = DATA.model_copy(
            update={
                "store": Store(name="Mercado", id=random_cnpj()),
                "purchase": Purchase(purchased_at=datetime(2025, 3, 15, hour)),
                "items": [
                    Item(
                        raw_description="SORVETE",
                        product=Product(name=name),
                        category=category,
                    ),
                    Item(
                        raw_description="XPTO", category="BAZAR"
                    ),  # no product: LLM's category stays
                ],
            }
        )
        save_node.node_save(s)
        with psycopg.connect(DATABASE_URL) as conn:
            return conn.execute(
                "SELECT id, category::text FROM purchase_items WHERE purchase_id = %s ORDER BY position",
                (s["uuid"],),
            ).fetchall()

    ana, bia = new_user(), new_user()
    [(item_id, first), (_, other)] = save(ana, 10, "LATICÍNIOS")
    assert (first, other) == ("LATICÍNIOS", "BAZAR")

    # Ana fixes the category (what PATCH /items does).
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute(
            "UPDATE purchase_items SET category = 'DOCES' WHERE id = %s", (item_id,)
        )

    assert [c for _, c in save(ana, 11, "LATICÍNIOS")] == [
        "DOCES",
        "BAZAR",
    ]  # her fix wins
    assert [c for _, c in save(bia, 11, "LATICÍNIOS")] == [
        "LATICÍNIOS",
        "BAZAR",
    ]  # Bia gets the LLM's


def test_brand_key_ignores_case_accents_and_spaces():
    assert brand_key("Pilão") == brand_key(" PILAO ") == brand_key("pilão") == "pilao"
    assert brand_key("Tio  João") == "tio joao"


def test_upsert_brand_dedupes_spellings_and_keeps_the_first():
    first = f"Pilão {uuid4()}"
    with psycopg.connect(DATABASE_URL) as conn:
        a = upsert_brand(conn, first)
        b = upsert_brand(conn, first.upper().replace("Ã", "A"))
    assert a == b
    assert row("SELECT name, logo, searched_at FROM brands WHERE id = %s", a) == (
        first,
        None,
        None,
    )


def test_a_brand_display_name_cannot_carry_decoration_for_everyone():
    """Brands are global and the first spelling is shown to every user with that brand: combining
    marks (strikethrough, zalgo) and compatibility forms (fullwidth) are cleaned, accents stay."""
    plain = f"Nestlé {uuid4().hex[:8]}"
    decorated = "".join(c + "\u0336" for c in plain)  # strikethrough on every letter
    fullwidth = plain.replace("Nestl", "\uff2e\uff45\uff53\uff54\uff4c")
    with psycopg.connect(DATABASE_URL) as conn:
        a = upsert_brand(conn, decorated)
        assert upsert_brand(conn, fullwidth) == a == upsert_brand(conn, plain)
    assert row("SELECT name FROM brands WHERE id = %s", a) == (plain,)


def test_upsert_brand_does_not_lock_an_existing_brand():
    """Brands are shared by many receipts, and a save holds its transaction through the S3 upload."""
    name = f"Nestlé {uuid4()}"
    with psycopg.connect(DATABASE_URL) as conn:
        brand_id = upsert_brand(conn, name)
    with (
        psycopg.connect(DATABASE_URL) as first,
        psycopg.connect(DATABASE_URL) as second,
    ):
        upsert_brand(first, name)  # transaction still open
        second.execute("SET lock_timeout = '1s'")
        assert upsert_brand(second, name) == brand_id


def test_brand_spaces_are_cleaned_and_blank_means_no_brand():
    brand, name, user = f"Itambé {uuid4()}", f"Leite {uuid4()}", new_user()
    with psycopg.connect(DATABASE_URL) as conn:
        spaced = upsert_product(conn, user, name, f"  {brand}  ", None, None)
        blank = upsert_product(conn, user, f"{name} 2", "   ", None, None)
    assert row(
        "SELECT b.name FROM products p JOIN brands b ON b.id = p.brand_id WHERE p.id = %s",
        spaced,
    ) == (brand,)
    assert row("SELECT brand_id FROM products WHERE id = %s", blank) == (None,)


def test_unbranded_products_still_dedupe():
    name, user = f"Banana prata {uuid4()}", new_user()
    with psycopg.connect(DATABASE_URL) as conn:
        a = upsert_product(conn, user, name, None, None, None)
        b = upsert_product(conn, user, name.lower(), None, None, None)
    assert a == b
    assert row("SELECT brand_id FROM products WHERE id = %s", a) == (None,)


def test_s3_failure_rolls_back_db(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3(fail=True))
    s = state(new_user())
    with pytest.raises(RuntimeError):
        save_node.node_save(s)
    assert row("SELECT count(*) FROM purchases WHERE id = %s", s["uuid"]) == (0,)


def test_no_transaction_is_open_while_the_photo_uploads(monkeypatch):
    """A transaction held across S3 would keep row locks (shared gtins and brands) and a pool
    connection for the whole upload: other users' saves would wait on it, or deadlock."""
    open_transactions = []

    class WatchingS3(FakeS3):
        def put_object(self, **kw):
            open_transactions.append(
                row(
                    """SELECT count(*) FROM pg_stat_activity
                       WHERE datname = current_database() AND state LIKE 'idle in transaction%%'"""
                )[0]
            )
            super().put_object(**kw)

    monkeypatch.setattr(save_node, "s3", WatchingS3())
    save_node.node_save(state(new_user()))
    assert open_transactions == [0]


def test_a_failed_save_removes_the_uploaded_photo(monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(save_node, "s3", s3)
    s = state(new_user())
    s["save_status"] = "not-a-status"  # the purchases CHECK constraint refuses it
    with pytest.raises(psycopg.errors.CheckViolation):
        save_node.node_save(s)
    assert s3.keys == []
    assert row("SELECT count(*) FROM purchases WHERE id = %s", s["uuid"]) == (0,)


def test_cancel_before_the_upload_saves_nothing(monkeypatch):
    s3 = FakeS3()
    monkeypatch.setattr(save_node, "s3", s3)
    s = state(new_user()) | {"is_cancelled": lambda: True}
    with pytest.raises(save_node.UploadCancelled):
        save_node.node_save(s)
    assert row("SELECT count(*) FROM purchases WHERE id = %s", s["uuid"]) == (0,)
    assert s3.keys == []


def test_cancel_during_the_upload_does_not_commit(monkeypatch):
    # The user cancels while the photo goes to S3: the check right before the commit refuses it.
    cancelled = []
    s3 = FakeS3()
    put = s3.put_object
    s3.put_object = lambda **kw: (put(**kw), cancelled.append(1))  # type: ignore[method-assign]
    monkeypatch.setattr(save_node, "s3", s3)
    s = state(new_user()) | {"is_cancelled": lambda: bool(cancelled)}
    with pytest.raises(save_node.UploadCancelled):
        save_node.node_save(s)
    assert row("SELECT count(*) FROM purchases WHERE id = %s", s["uuid"]) == (0,)
    assert row("SELECT count(*) FROM purchase_items") == (0,)
    assert s3.keys == []  # the image is removed too


def test_not_cancelled_still_saves(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    s = state(new_user()) | {"is_cancelled": lambda: False}
    save_node.node_save(s)
    assert row("SELECT count(*) FROM purchases WHERE id = %s", s["uuid"]) == (1,)


def test_cached_products_reads_gtins():
    key = f"9{uuid4().int % 10**13:013}"  # unique per run: gtins outlives the tests
    name = f"Detergente {uuid4()}"
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute(
            """INSERT INTO gtins (gtin, name, brand, package_size, package_unit, category)
               VALUES (%s, %s, 'Ypê', 500, 'ml', 'LIMPEZA')""",
            (key, name),
        )
    assert cached_products([key, "00000000000000"]) == {
        key: (
            Product(name=name, brand="Ypê", package_size=500, package_unit="ml"),
            "LIMPEZA",
        )
    }


def random_gtin() -> str:
    """A fresh valid EAN-13 per run (gtins outlives the tests): one of the 10 last digits passes."""
    base = f"789{uuid4().int % 10**9:09}"
    return next(c for i in range(10) if gtin_key(c := f"{base}{i}"))


def save_items(user_id, items, cnpj=None, hour=10):
    s = state(user_id)
    s["data"] = DATA.model_copy(
        update={
            "store": Store(name="Mercado", id=cnpj or random_cnpj()),
            "purchase": Purchase(purchased_at=datetime(2025, 3, 15, hour)),
            "items": items,
        }
    )
    save_node.node_save(s)
    with psycopg.connect(DATABASE_URL) as conn:
        return [
            r[0]
            for r in conn.execute(
                "SELECT product_id FROM purchase_items WHERE purchase_id = %s ORDER BY position",
                (s["uuid"],),
            )
        ]


def product_of(product_id):
    return row("SELECT user_id, name FROM products WHERE id = %s", product_id)


def test_known_barcode_creates_the_users_own_product_from_the_cache(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    code, name = random_gtin(), f"Papel {uuid4()}"
    cached = Item(  # what the lookup node makes of a gtins hit
        raw_description="P HIF",
        code=code,
        product=Product(name=name, brand="Sublime", package_size=12, package_unit="un"),
    )
    ana, bia = new_user(), new_user()
    [ana_product] = save_items(ana, [cached])
    [bia_product] = save_items(bia, [cached])
    # Each user gets their own row: nobody can edit or rename the other's product.
    assert ana_product != bia_product
    assert product_of(ana_product) == (UUID(ana), name)
    assert product_of(bia_product) == (UUID(bia), name)
    assert row("SELECT count(*) FROM gtins WHERE gtin = %s", gtin_key(code)) == (0,)


def test_search_backed_interpretation_enters_the_cache_as_values(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    code, name = random_gtin(), f"Papel {uuid4()}"
    item = Item(
        raw_description="P HIF",
        code=code,
        product=Product(
            name=name, brand="  Sublime ", package_size=12, package_unit="un"
        ),
        category="HIGIENE PESSOAL",
        used_search=True,
    )
    save_items(new_user(), [item])
    assert row(
        """SELECT name, brand, package_size::int, package_unit, category::text
           FROM gtins WHERE gtin = %s""",
        gtin_key(code),
    ) == (name, "Sublime", 12, "un", "HIGIENE PESSOAL")


def test_guess_without_search_stays_out_of_the_cache(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    code = random_gtin()
    save_items(
        new_user(),
        [
            Item(
                raw_description="CHICK BITS REZ",
                code=code,
                product=Product(name=f"Frango {uuid4()}"),
            )
        ],
    )
    assert row("SELECT count(*) FROM gtins WHERE gtin = %s", gtin_key(code)) == (0,)


def test_a_users_own_product_wins_over_the_cache(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    user_id, cnpj, code = new_user(), random_cnpj(), random_gtin()
    [mine] = save_items(
        user_id,
        [Item(raw_description="X", code=code, product=Product(name=f"Meu {uuid4()}"))],
        cnpj,
        10,
    )
    cached = Item(
        raw_description="X", code=code, product=Product(name=f"Cache {uuid4()}")
    )
    assert save_items(user_id, [cached], cnpj, 11) == [mine]


def test_cache_conflict_keeps_the_first_entry(monkeypatch):
    monkeypatch.setattr(save_node, "s3", FakeS3())
    code, first, second = random_gtin(), f"Primeiro {uuid4()}", f"Segundo {uuid4()}"

    def interpreted(name):
        return Item(
            raw_description="X", code=code, product=Product(name=name), used_search=True
        )

    save_items(new_user(), [interpreted(first)])
    [second_product] = save_items(new_user(), [interpreted(second)])  # saved fine
    assert product_of(second_product)[1] == second
    assert row("SELECT name FROM gtins WHERE gtin = %s", gtin_key(code)) == (first,)


def test_another_users_receipt_never_changes_a_store(monkeypatch):
    """Same CNPJ, a fake name and address: the other user's store keeps its own data."""
    monkeypatch.setattr(save_node, "s3", FakeS3())
    cnpj, ana, bia = random_cnpj(), new_user(), new_user()

    def save(user_id, name, address, hour):
        s = state(user_id)
        s["data"] = DATA.model_copy(
            update={
                "store": Store(name=name, id=cnpj, address=address),
                "purchase": Purchase(purchased_at=datetime(2025, 3, 15, hour)),
            }
        )
        s["store_logo"] = f"https://x.com/{name}.png"
        save_node.node_save(s)
        return row("SELECT store_id FROM purchases WHERE id = %s", s["uuid"])[0]  # type: ignore[index]

    real = save(UUID(ana), "Mercado Real", "Rua A", 10)
    fake = save(bia, "FAKE LTDA", "Rua Falsa", 10)
    assert real != fake
    assert row(
        "SELECT user_id, name, address, logo FROM stores WHERE id = %s", real
    ) == (UUID(ana), "Mercado Real", "Rua A", "https://x.com/Mercado Real.png")
    assert row("SELECT user_id, name, address FROM stores WHERE id = %s", fake) == (
        UUID(bia),
        "FAKE LTDA",
        "Rua Falsa",
    )
    # Ana's next receipt reuses her own row, and may update it (it is hers).
    assert save(ana, "Mercado Real 2", "Rua B", 11) == real
    assert row("SELECT name FROM stores WHERE id = %s", real) == ("Mercado Real 2",)
    assert row("SELECT count(*) FROM stores WHERE cnpj = %s", format_cnpj(cnpj)) == (2,)


def test_upsert_product_does_not_lock_an_existing_product():
    """A save holds its transaction through the S3 upload: a locked product would block (or
    deadlock) a second receipt of the same user."""
    user, name = new_user(), f"Leite {uuid4()}"
    with psycopg.connect(DATABASE_URL) as conn:
        product_id = upsert_product(conn, user, name, None, None, None)
    with (
        psycopg.connect(DATABASE_URL) as first,
        psycopg.connect(DATABASE_URL) as second,
    ):
        upsert_product(first, user, name, None, None, None)  # transaction still open
        second.execute("SET lock_timeout = '1s'")
        assert upsert_product(second, user, name, None, None, None) == product_id


def test_products_are_unique_per_user_not_global():
    name, ana, bia = f"Café {uuid4()}", new_user(), new_user()
    with psycopg.connect(DATABASE_URL) as conn:
        a = upsert_product(conn, ana, name, "Pilão", 500, "g")
        b = upsert_product(conn, bia, name, "Pilão", 500, "g")
        again = upsert_product(conn, ana, name.upper(), "PILÃO", 500, "g")
    assert a != b and again == a


def test_store_logo_is_searched_per_user_never_borrowed(monkeypatch):
    """A fake name under a real CNPJ must not reach another user's logo: each user's store row is
    looked at (and searched) on its own."""
    from workflow.extraction.nodes.store_logo import node as logo_node

    monkeypatch.setattr(save_node, "s3", FakeS3())
    monkeypatch.setattr(logo_node, "TAVILY_API_KEY", "key")
    searched = []
    monkeypatch.setattr(
        logo_node,
        "find_logo",
        lambda cnpj, name: searched.append(name) or "https://x/l.png",
    )
    cnpj, ana, bia = random_cnpj(), new_user(), new_user()

    def run(user_id, name):
        s = state(user_id)
        s["data"] = DATA.model_copy(update={"store": Store(name=name, id=cnpj)})
        out = logo_node.node_store_logo(s)
        s.update(out)  # type: ignore[typeddict-item]
        save_node.node_save(s)
        return out

    assert run(ana, "Real") == {"store_logo": "https://x/l.png"}
    assert run(bia, "Falso") == {
        "store_logo": "https://x/l.png"
    }  # not skipped: her own row
    assert searched == ["Real", "Falso"]
    # A user's second receipt reuses their saved logo, no new search.
    s2 = state(ana)
    s2["data"] = DATA.model_copy(update={"store": Store(name="Real", id=cnpj)})
    assert logo_node.node_store_logo(s2) == {}
