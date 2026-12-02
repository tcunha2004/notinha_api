-- The complete CURRENT schema. The compose Postgres runs it automatically ONLY on its first start
-- (empty volume), so a new database is born up to date. Existing databases change through
-- db/migrations/ (`PYTHONPATH=src uv run python -m api.migrate`), never by re-running this file.
--
-- Every migration must also be reflected here, and listed in schema_version at the bottom:
-- tests/test_migrate.py fails when this file and baseline + migrations disagree.

CREATE TABLE users (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    google_sub text NOT NULL UNIQUE,  -- Google's permanent user ID (the email can change)
    email      text NOT NULL,
    name       text NOT NULL,
    picture    text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Each user has their own stores: one user's receipt can never rename another's store or logo.
CREATE TABLE stores (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id    uuid NOT NULL REFERENCES users (id),
    cnpj       text NOT NULL,
    name       text,
    address    text,
    logo       text,  -- image URL found on the web (store_logo node); NULL = not found
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, cnpj)
);

-- Same values as PaymentMethod in src/workflow/extraction/nodes/extract/models.py
CREATE TYPE payment_method AS ENUM ('DÉBITO', 'CRÉDITO', 'PIX', 'DINHEIRO');

-- Same values as ItemCategory in src/workflow/extraction/nodes/extract/models.py
CREATE TYPE item_category AS ENUM (
    'HORTIFRUTI', 'CARNES', 'PEIXES E FRUTOS DO MAR', 'FRIOS', 'LATICÍNIOS', 'PADARIA',
    'MERCEARIA', 'MATINAIS', 'BISCOITOS E SNACKS', 'DOCES', 'CONGELADOS', 'BEBIDAS',
    'BEBIDAS ALCOÓLICAS', 'LIMPEZA', 'HIGIENE PESSOAL', 'BEBÊ', 'PET', 'BAZAR',
    'MEDICAMENTOS', 'VITAMINAS E SUPLEMENTOS', 'SAÚDE', 'BELEZA', 'OUTROS'
);

-- Nullable columns: a "needs_review" purchase may come from a partial extraction.
CREATE TABLE purchases (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id        uuid NOT NULL REFERENCES users (id),
    store_id       uuid REFERENCES stores (id),
    purchased_at   timestamp,  -- local time as printed on the receipt, no timezone
    total_amount   numeric,
    payment_method payment_method,  -- NULL = not read, or another method
    s3_object_key  text NOT NULL,
    status         text NOT NULL CHECK (status IN ('ok', 'needs_review')),
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON purchases (user_id);
CREATE INDEX ON purchases (store_id);
-- One purchase per receipt: the same user can't save the same store at the same date/time twice, even
-- when two uploads race. A NULL store or date (partial "needs_review" extraction) never conflicts.
CREATE UNIQUE INDEX purchases_receipt_idx ON purchases (user_id, store_id, purchased_at);

-- One row per brand, shared by every user (the key hides case/accents/spaces, so no user can make a
-- brand mean something else for another). Its logo is searched in the background after an upload.
CREATE TABLE brands (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text NOT NULL,         -- spelling of the first time it was saved ("Pilão")
    key         text NOT NULL UNIQUE,  -- name normalized: lowercase, no accents, single spaces ("pilao")
    logo        text,                  -- URL found on the web; NULL = not found (or not searched yet)
    searched_at timestamptz,           -- NULL = logo not searched yet
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- Standardized product, the same across stores (interpreted by the LLM from raw_description).
-- Each user has their own: a product made by hand, or any text a receipt carried, is visible only to them.
CREATE TABLE products (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id      uuid NOT NULL REFERENCES users (id),
    name         text NOT NULL,  -- casing of the first time it was saved
    brand_id     uuid REFERENCES brands (id),  -- NULL = no brand
    package_size numeric,  -- in package_unit; NULL for items sold by weight/volume
    package_unit text CHECK (package_unit IN ('g', 'ml', 'un')),
    created_at   timestamptz NOT NULL DEFAULT now()
);
-- Product identity, per user. lower(): "Café" and "café" are the same product.
-- NULLS NOT DISTINCT: two "Banana prata" with brand_id NULL are the same product, not two.
CREATE UNIQUE INDEX products_identity_idx
    ON products (user_id, lower(name), brand_id, package_size, package_unit) NULLS NOT DISTINCT;

-- What a barcode (GTIN/EAN) is, found by a web search. Shared by every user.
-- Only search-backed interpretations go in: an LLM guess must not spread to everyone.
-- It holds the product's values, never a reference to a user's product: each user's save creates or
-- reuses THEIR OWN product from them.
CREATE TABLE gtins (
    gtin         text PRIMARY KEY,  -- 14 digits, zero-padded
    name         text NOT NULL,
    brand        text,              -- brand name as text (see brands); NULL = no brand
    package_size numeric,
    package_unit text CHECK (package_unit IN ('g', 'ml', 'un')),
    category     item_category,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE purchase_items (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    purchase_id     uuid NOT NULL REFERENCES purchases (id) ON DELETE CASCADE,
    position        bigserial,  -- insertion order = order printed on the receipt
    raw_description text,       -- as printed; NULL for items the user added by hand
    code            text,
    quantity        numeric,
    unit            text,  -- UN, KG, L, ... (as printed)
    unit_price      numeric,
    discount        numeric NOT NULL DEFAULT 0,
    total_amount    numeric,
    category        item_category,  -- NULL = not categorized (LLM unsure, or added by hand)
    product_id      uuid REFERENCES products (id),  -- its name is the item's name; NULL = not identified
    smart_list_hit  boolean NOT NULL DEFAULT false   -- was on the user's Lista Inteligente when this receipt arrived
);
CREATE INDEX ON purchase_items (purchase_id);
CREATE INDEX ON purchase_items (product_id);
CREATE INDEX ON purchase_items (code);  -- store + code lookup in the save node

-- Lista Inteligente: the day's list of each user, rewritten by the daily run (workflow/smart_list).
CREATE TABLE smart_list_items (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id          uuid NOT NULL REFERENCES users (id),
    key              text NOT NULL,   -- item key (smart_list_names.item_key): "leite integral"
    name             text NOT NULL,   -- item name, for display
    category         item_category,
    typical_quantity numeric NOT NULL,  -- median quantity per purchase, in typical_unit (as printed)
    typical_unit     text NOT NULL,     -- UN, KG, L... as printed
    typical_amount   numeric,           -- median amount in `measure`; NULL = not comparable
    measure          text CHECK (measure IN ('g', 'ml', 'un')),
    interval_days    numeric NOT NULL,  -- median days between purchases
    last_bought_at   date NOT NULL,
    urgency          numeric NOT NULL,  -- ordering only, never shown
    prices           jsonb NOT NULL DEFAULT '{}',  -- {store_id: estimated cost of the typical quantity}
    created_at       timestamptz NOT NULL DEFAULT now(),  -- = run time, kept by same-day rewrites; checks after it belong to this list
    UNIQUE (user_id, key)
);

-- Items checked off by hand. They count as purchases until a receipt replaces them,
-- and live outside smart_list_items so the daily rewrite keeps them.
CREATE TABLE smart_list_checks (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id    uuid NOT NULL REFERENCES users (id),
    key        text NOT NULL,
    checked_at timestamptz NOT NULL DEFAULT now(),
    amount     numeric,  -- typical_amount at check time, in `measure`
    measure    text,
    warned     boolean NOT NULL DEFAULT false,  -- a daily run found no receipt sent after it
    dismissed  boolean NOT NULL DEFAULT false   -- "Não tenho a nota"
);
CREATE INDEX ON smart_list_checks (user_id, key);

-- Lista Inteligente: the item of the user's list each product name belongs to ("Café em pó" → "Café").
-- Decided once per name by the LLM (workflow/smart_list/nodes/group_names) and kept.
CREATE TABLE smart_list_names (
    user_id   uuid NOT NULL REFERENCES users (id),
    name_key  text NOT NULL,  -- product name normalized (brand_key)
    item_key  text NOT NULL,  -- item name normalized (brand_key) = smart_list_items.key
    item_name text NOT NULL,  -- item name for display
    PRIMARY KEY (user_id, name_key)
);

-- Which migrations (db/migrations/*.sql) this schema already includes.
CREATE TABLE schema_version (
    version    text PRIMARY KEY,  -- migration file name without .sql
    applied_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO schema_version (version) VALUES
    ('0001_baseline'),
    ('0002_smart_list'),
    ('0003_gtin_cache'),
    ('0004_smart_list_v2'),
    ('0005_purchases_unique_receipt'),
    ('0006_per_user_catalog');
