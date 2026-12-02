import logging
import mimetypes
import unicodedata
from collections.abc import Callable
from datetime import datetime
from typing import cast
from uuid import UUID

import boto3
import psycopg
from botocore.config import Config

from common.db import connect
from common.names import brand_key
from common.settings import AWS_REGION, S3_BUCKET_NAME
from workflow.extraction.nodes.extract.models import Item
from workflow.extraction.nodes.lookup.node import gtin_key
from workflow.extraction.state import GraphState

log = logging.getLogger(__name__)

# Photo links (purchases router) on the bucket's regional host, signed with SigV4. boto3's default puts them
# on the global host, which S3 answers with a redirect (or a 400 once signed with SigV4), with legacy SigV2.
s3 = boto3.client(
    "s3",
    region_name=AWS_REGION,
    config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
)


class DuplicatePurchase(Exception):
    """The user already saved a purchase from this store at this exact date and time."""

    def __init__(self, purchase_id: UUID):
        super().__init__("This invoice was already saved")
        self.purchase_id = purchase_id


class UploadCancelled(Exception):
    """The user cancelled the upload before the purchase was committed: nothing is saved."""


def s3_key(user_id: str, purchase_id: UUID, media_type: str) -> str:
    """Where the invoice image lives inside the bucket (S3_BUCKET_NAME in .env)."""
    extension = mimetypes.guess_extension(media_type) or ""
    return f"{user_id}/{purchase_id}{extension}"


def find_or_create_product(
    conn: psycopg.Connection, user_id: str, store_id: UUID | None, item: Item
) -> UUID | None:
    """The product of this item line, or None when it can't be identified."""
    # 1. Same store + same code: the store's own catalog code, so it's surely the same product
    #    (even if the LLM named it differently this time).
    #    Only this user's purchases, latest first: renaming an item re-links it to another
    #    product, and that choice must carry to their next receipts, not leak into other users'.
    if store_id and item.code:
        row = conn.execute(
            """SELECT pi.product_id FROM purchase_items pi
               JOIN purchases p ON p.id = pi.purchase_id
               WHERE p.user_id = %s AND p.store_id = %s AND pi.code = %s
                 AND pi.product_id IS NOT NULL
               ORDER BY pi.position DESC
               LIMIT 1""",
            (user_id, store_id, item.code),
        ).fetchone()
        if row:
            return row[0]

    # 2. Same name + brand + size + unit, in any of the user's stores; or a new product of theirs.
    #    The values come from the interpretation, or from the gtins cache (lookup node): the cache
    #    never gives a row, each user always gets their own product.
    p = item.product
    if not (p and p.name):
        return None
    product_id = upsert_product(
        conn, user_id, p.name, p.brand, p.package_size, p.package_unit
    )
    # Only search-backed interpretations go into the shared cache: a guess must not reach every user.
    if item.used_search and (key := gtin_key(item.code)):
        conn.execute(
            """INSERT INTO gtins (gtin, name, brand, package_size, package_unit, category)
               VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (gtin) DO NOTHING""",
            (
                key,
                p.name,
                " ".join((p.brand or "").split()) or None,
                p.package_size,
                p.package_unit,
                item.category,
            ),
        )
    return product_id


def remembered_category(
    conn: psycopg.Connection, user_id: str, product_id: UUID | None
) -> str | None:
    """The category of this user's latest line with this product, so a fix carries to the next receipts.
    None for an unidentified product or one they never had categorized."""
    # ponytail: "latest" is insertion order (position). Fixing an OLD receipt loses to a newer line
    # of the same product; add category_edited_at (or propagate the fix) if that bites.
    if product_id is None:
        return None
    row = conn.execute(
        """SELECT pi.category::text FROM purchase_items pi
           JOIN purchases p ON p.id = pi.purchase_id
           WHERE p.user_id = %s AND pi.product_id = %s AND pi.category IS NOT NULL
           ORDER BY pi.position DESC
           LIMIT 1""",
        (user_id, product_id),
    ).fetchone()
    return row[0] if row else None


def display_name(name: str) -> str:
    """The spelling a brand is shown with, to every user: brand_key ignores combining marks and
    compatibility forms, so without this the first user to type a brand could decorate it for all
    (strikethrough, zalgo, fullwidth letters). Accents stay (é is one letter after NFKC)."""
    clean = "".join(
        c
        for c in unicodedata.normalize("NFKC", name)
        if unicodedata.category(c) != "Mn"
    )
    return clean or name


def upsert_brand(conn: psycopg.Connection, name: str) -> UUID:
    """Id of the brand with this name (see brand_key), created if new.
    Keeps the first saved spelling."""
    key = brand_key(name)
    # Read first: an upsert would lock the row until commit, and a save keeps its transaction open
    # through the S3 upload. Brands are shared by many receipts, so they'd wait or deadlock.
    if row := conn.execute("SELECT id FROM brands WHERE key = %s", (key,)).fetchone():
        return row[0]
    # DO UPDATE (a no-op) covers another transaction creating it in between: RETURNING gives its id.
    row = conn.execute(
        """INSERT INTO brands (name, key) VALUES (%s, %s)
           ON CONFLICT (key) DO UPDATE SET name = brands.name
           RETURNING id""",
        (display_name(name), key),
    ).fetchone()
    return row[0]  # type: ignore[index]


def upsert_product(
    conn: psycopg.Connection,
    user_id: str,
    name: str,
    brand: str | None,
    package_size: float | None,
    package_unit: str | None,
) -> UUID:
    """Id of the user's product with these values (name ignoring case), created if new.
    The brand comes in as text and becomes brand_id here (see upsert_brand).
    Never changes an existing product."""
    brand = " ".join((brand or "").split())
    brand_id = upsert_brand(conn, brand) if brand else None
    # Read first, like upsert_brand: an upsert locks the existing row until commit, and a save keeps
    # its transaction open through the S3 upload, so a second receipt of the same user with the
    # same products would wait (or deadlock when their order differs).
    # ponytail: two receipts of one user at once, with several NEW products in opposite order, can
    # still deadlock (each insert waits for the other's uncommitted row). Rare; Postgres aborts one.
    if row := conn.execute(
        """SELECT id FROM products
           WHERE user_id = %s AND lower(name) = lower(%s) AND brand_id IS NOT DISTINCT FROM %s
             AND package_size IS NOT DISTINCT FROM %s AND package_unit IS NOT DISTINCT FROM %s""",
        (user_id, name, brand_id, package_size, package_unit),
    ).fetchone():
        return row[0]
    # The ON CONFLICT columns must match products_identity_idx (schema.sql) exactly.
    # DO UPDATE (a no-op that keeps the saved casing) instead of DO NOTHING covers another
    # transaction creating it in between: RETURNING gives its id.
    row = conn.execute(
        """INSERT INTO products (user_id, name, brand_id, package_size, package_unit)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (user_id, lower(name), brand_id, package_size, package_unit)
           DO UPDATE SET name = products.name
           RETURNING id""",
        (user_id, name, brand_id, package_size, package_unit),
    ).fetchone()
    return row[0]  # type: ignore[index]


def remove_replaced(
    conn: psycopg.Connection, user_id: str, purchase_id: UUID
) -> tuple[str | None, datetime | None, list[UUID]]:
    """Deletes the purchase a re-read replaces (its lines go with it). Returns its photo's S3 key, its
    creation time and the products of its lines that were smart-list hits. (None, None, []) when it is
    not there (anymore) or not the user's: the read is then saved as a plain new purchase."""
    hits = [
        r[0]
        for r in conn.execute(
            """SELECT DISTINCT pi.product_id FROM purchase_items pi
               JOIN purchases p ON p.id = pi.purchase_id
               WHERE p.id = %s AND p.user_id = %s AND pi.smart_list_hit
                 AND pi.product_id IS NOT NULL""",
            (purchase_id, user_id),
        )
    ]
    row = conn.execute(
        """DELETE FROM purchases WHERE id = %s AND user_id = %s
           RETURNING s3_object_key, created_at""",
        (purchase_id, user_id),
    ).fetchone()
    return (row[0], row[1], hits) if row else (None, None, [])


def node_save(state: GraphState) -> dict:
    key = s3_key(state["user_id"], state["uuid"], state["media_type"])
    cancelled = state.get("is_cancelled") or (lambda: False)

    # The photo goes up BEFORE the transaction: a transaction open across the upload would hold its
    # row locks (shared gtins and brands, the user's store) and a pool connection for seconds.
    if cancelled():
        raise UploadCancelled
    s3.put_object(
        Bucket=S3_BUCKET_NAME,
        Key=key,
        Body=state["image"],
        ContentType=state["media_type"],
    )
    try:
        old_key, purchase_id = _save_rows(state, key, cancelled)
    except BaseException:
        # Nothing was committed: the new photo must not stay behind (best effort, a leftover is an
        # orphan object, never a broken purchase).
        try:
            s3.delete_object(Bucket=S3_BUCKET_NAME, Key=key)
        except Exception:
            log.warning("Could not remove the unsaved photo %s", key, exc_info=True)
        raise

    # Committed: only now the old photo can go (before, a failure would leave a live purchase pointing
    # to a deleted image). Best effort: the worst case is an orphan object, never a lost purchase.
    if old_key:
        try:
            s3.delete_object(Bucket=S3_BUCKET_NAME, Key=old_key)
        except Exception:
            log.warning(
                "Could not remove the replaced photo %s", old_key, exc_info=True
            )
    return {"purchase_id": purchase_id}


def _save_rows(
    state: GraphState, key: str, cancelled: Callable[[], bool]
) -> tuple[str | None, UUID]:
    """Store, purchase and lines in ONE transaction (commits at the end of the block, rolls back on
    any exception). Returns the photo key of the purchase this read replaced (None if none) and the id
    the purchase was saved under: the replaced one's, else the upload's."""
    data = state["data"]  # type: ignore[typeddict-item]
    store, purchase = data.store, data.purchase
    purchase_id = state["uuid"]
    old_key = created_at = (
        None  # the replaced purchase's: the new one keeps its created_at
    )
    with connect() as conn:
        store_id = None
        # The store is the user's own row: a receipt only ever changes its owner's store.
        if store and store.id:  # no CNPJ = can't identify the store, leave it null
            row = conn.execute(
                """INSERT INTO stores (user_id, cnpj, name, address, logo) VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (user_id, cnpj) DO UPDATE SET
                       name = COALESCE(EXCLUDED.name, stores.name),
                       address = COALESCE(EXCLUDED.address, stores.address),
                       logo = COALESCE(EXCLUDED.logo, stores.logo)
                   RETURNING id""",
                (
                    state["user_id"],
                    store.id,
                    store.name,
                    store.address,
                    state.get("store_logo"),
                ),
            ).fetchone()
            store_id = row[0]  # type: ignore[index]

        # created_at stays the old one: it dates a receipt whose date wasn't read and orders the
        # "Falta a nota" warnings, so a re-read must not make an old purchase look new.
        # A re-read replaces the old purchase in this same transaction: delete first, so the unique index
        # below doesn't see it, and so that anything that fails from here on (a duplicate of ANOTHER
        # purchase, a cancel) rolls the delete back and the old purchase stays. The new purchase takes
        # the old one's id (DELETE and INSERT with the same PK in one transaction; only purchase_items
        # references purchases, with cascade), so links to it keep working.
        hit_products: list[UUID] = []
        if replaced := state.get("replace_purchase_id"):
            old_key, created_at, hit_products = remove_replaced(
                conn, state["user_id"], replaced
            )
            if created_at is not None:  # it existed (created_at is NOT NULL)
                purchase_id = replaced

        # The unique index purchases_receipt_idx (user, store, date/time) is what refuses a repeated
        # receipt, even when two uploads race (the store upsert above already makes the second one
        # wait for the first to commit; the index is the guarantee). ON CONFLICT keeps the
        # transaction usable (no rollback needed to read).
        for _ in range(3):
            inserted = conn.execute(
                """INSERT INTO purchases (id, user_id, store_id, purchased_at, total_amount,
                                          payment_method, s3_object_key, status, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s, now()))
                   ON CONFLICT (user_id, store_id, purchased_at) DO NOTHING
                   RETURNING id""",
                (
                    purchase_id,
                    state["user_id"],
                    store_id,
                    purchase and purchase.purchased_at,
                    purchase and purchase.total_amount,
                    purchase and purchase.payment_method,
                    key,
                    state["save_status"],  # type: ignore[typeddict-item]
                    created_at,
                ),
            ).fetchone()
            if inserted:
                break
            existing = conn.execute(
                """SELECT id FROM purchases
                   WHERE user_id = %s AND store_id = %s AND purchased_at = %s""",
                (state["user_id"], store_id, purchase and purchase.purchased_at),
            ).fetchone()
            if existing:
                # Raising rolls back the store upsert too (and node_save removes the new photo).
                raise DuplicatePurchase(existing[0])
            # The conflicting purchase was deleted between the INSERT and this SELECT: the receipt is
            # free now, so insert again.
        else:
            raise RuntimeError(
                "The purchase keeps conflicting with one that keeps vanishing"
            )
        # One by one (not executemany): each line can find the product of the lines saved before it.
        for i in cast(
            list[Item], data.items
        ):  # the lookup node turned every line into an Item
            product_id = find_or_create_product(conn, state["user_id"], store_id, i)
            category = (
                remembered_category(conn, state["user_id"], product_id) or i.category
            )
            conn.execute(
                """INSERT INTO purchase_items (purchase_id, raw_description, code, quantity,
                                               unit, unit_price, discount, total_amount, category,
                                               product_id)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    purchase_id,
                    i.raw_description,
                    i.code,
                    i.quantity,
                    i.unit,
                    i.unit_price,
                    i.discount,
                    i.total_amount,
                    category,
                    product_id,
                ),
            )

        if hit_products:  # the old lines already settled these on the Lista Inteligente
            conn.execute(
                "UPDATE purchase_items SET smart_list_hit = true WHERE purchase_id = %s AND product_id = ANY(%s)",
                (purchase_id, hit_products),
            )

        # The last word before the commit: a cancel that came during the work above (or the upload)
        # wins, and rolls back.
        # ponytail: a cancel landing between this check and the commit (microseconds) still saves;
        # the job then turns `done` (see the router) and the frontend opens the purchase.
        if cancelled():
            raise UploadCancelled
    return old_key, purchase_id
