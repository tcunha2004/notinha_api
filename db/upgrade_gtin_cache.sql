-- Adds the gtins cache to a database created before it (schema.sql only runs on an empty volume).

-- What a barcode (GTIN/EAN) is, found by a web search. Shared by every user, like products.
-- Only search-backed interpretations go in: an LLM guess must not spread to everyone.
CREATE TABLE gtins (
    gtin       text PRIMARY KEY,  -- 14 digits, zero-padded
    product_id uuid NOT NULL REFERENCES products (id),
    category   item_category,
    created_at timestamptz NOT NULL DEFAULT now()
);
