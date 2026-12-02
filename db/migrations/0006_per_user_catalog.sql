-- Stores and products belong to one user each (issue #5): a receipt or a hand-made product of one user
-- can no longer rename a store or add a product that every other user sees.
-- gtins stays global but holds the product's values itself, never a reference to a user's product.
--
-- NOT backward compatible: the old code upserts stores ON CONFLICT (cnpj), which no longer exists.
-- Run this migration and deploy the new API / Lambda image together.
--
-- Existing shared rows are split: for each store/product, the first user (by id) among those whose
-- purchases use it keeps the original row (same id), every other user gets a copy with a new id, and
-- everything that pointed at the shared row is re-pointed per user. Rows no purchase uses have no
-- owner and are deleted: they carry no user data (a store of a deleted purchase, a product nobody
-- kept, a cache entry's product).

-- gtins: the cache keeps what the system validated (name, brand, size, category) instead of a product id.
ALTER TABLE gtins
    ADD COLUMN name         text,
    ADD COLUMN brand        text,
    ADD COLUMN package_size numeric,
    ADD COLUMN package_unit text CHECK (package_unit IN ('g', 'ml', 'un'));
UPDATE gtins g
   SET name = p.name, brand = b.name, package_size = p.package_size, package_unit = p.package_unit
  FROM products p LEFT JOIN brands b ON b.id = p.brand_id
 WHERE p.id = g.product_id;
ALTER TABLE gtins ALTER COLUMN name SET NOT NULL;
ALTER TABLE gtins DROP COLUMN product_id;

-- stores
ALTER TABLE stores ADD COLUMN user_id uuid REFERENCES users (id);
ALTER TABLE stores DROP CONSTRAINT stores_cnpj_key;

CREATE TEMP TABLE store_owner ON COMMIT DROP AS
SELECT s.id AS old_id, p.user_id,
       CASE WHEN row_number() OVER (PARTITION BY s.id ORDER BY p.user_id) = 1
            THEN s.id ELSE gen_random_uuid() END AS new_id
  FROM stores s JOIN purchases p ON p.store_id = s.id
 GROUP BY s.id, p.user_id;

INSERT INTO stores (id, user_id, cnpj, name, address, logo, created_at)
SELECT m.new_id, m.user_id, s.cnpj, s.name, s.address, s.logo, s.created_at
  FROM store_owner m JOIN stores s ON s.id = m.old_id
 WHERE m.new_id <> m.old_id;
UPDATE stores s SET user_id = m.user_id FROM store_owner m WHERE m.old_id = s.id AND m.new_id = s.id;
UPDATE purchases p SET store_id = m.new_id
  FROM store_owner m
 WHERE p.store_id = m.old_id AND p.user_id = m.user_id AND m.new_id <> m.old_id;
-- smart_list_items.prices is {store_id: cost}: rename each key to the user's own store (a key the user
-- has no purchase at is dropped; it was only ever written from their purchases).
UPDATE smart_list_items s
   SET prices = COALESCE((SELECT jsonb_object_agg(m.new_id::text, e.value)
                            FROM jsonb_each(s.prices) e
                            JOIN store_owner m ON m.old_id::text = e.key AND m.user_id = s.user_id),
                         '{}')
 WHERE s.prices <> '{}';
DELETE FROM stores WHERE user_id IS NULL;
ALTER TABLE stores ALTER COLUMN user_id SET NOT NULL;
ALTER TABLE stores ADD UNIQUE (user_id, cnpj);

-- products
ALTER TABLE products ADD COLUMN user_id uuid REFERENCES users (id);
DROP INDEX products_identity_idx;

CREATE TEMP TABLE product_owner ON COMMIT DROP AS
SELECT pr.id AS old_id, p.user_id,
       CASE WHEN row_number() OVER (PARTITION BY pr.id ORDER BY p.user_id) = 1
            THEN pr.id ELSE gen_random_uuid() END AS new_id
  FROM products pr
  JOIN purchase_items i ON i.product_id = pr.id
  JOIN purchases p ON p.id = i.purchase_id
 GROUP BY pr.id, p.user_id;

INSERT INTO products (id, user_id, name, brand_id, package_size, package_unit, created_at)
SELECT m.new_id, m.user_id, pr.name, pr.brand_id, pr.package_size, pr.package_unit, pr.created_at
  FROM product_owner m JOIN products pr ON pr.id = m.old_id
 WHERE m.new_id <> m.old_id;
UPDATE products pr SET user_id = m.user_id FROM product_owner m WHERE m.old_id = pr.id AND m.new_id = pr.id;
UPDATE purchase_items i SET product_id = m.new_id
  FROM purchases p, product_owner m
 WHERE p.id = i.purchase_id AND m.old_id = i.product_id AND m.user_id = p.user_id
   AND m.new_id <> m.old_id;
DELETE FROM products WHERE user_id IS NULL;
ALTER TABLE products ALTER COLUMN user_id SET NOT NULL;
CREATE UNIQUE INDEX products_identity_idx
    ON products (user_id, lower(name), brand_id, package_size, package_unit) NULLS NOT DISTINCT;
