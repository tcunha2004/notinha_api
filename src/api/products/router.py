from fastapi import APIRouter

from api.purchases.router import User
from common.db import connect

router = APIRouter(prefix="/products", tags=["products"])


@router.get("")
def list_products(user_id: User):
    """The user's own products, for the edit sheet's picker (nobody sees another user's).
    The picker filters on the device, so this returns the whole catalog."""
    # ponytail: whole catalog per call; add `?q=` + LIMIT when it reaches tens of thousands.
    with connect(dict_rows=True) as conn:
        return conn.execute(
            """SELECT p.id, p.name, b.name AS brand, b.logo AS brand_logo,
                      p.package_size::float8 AS package_size, p.package_unit
               FROM products p LEFT JOIN brands b ON b.id = p.brand_id
               WHERE p.user_id = %s
               ORDER BY lower(p.name), lower(b.name) NULLS FIRST, p.package_size""",
            (user_id,),
        ).fetchall()
