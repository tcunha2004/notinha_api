-- Lista Inteligente. IF NOT EXISTS: databases that ran the old upgrade_smart_list.sql by hand pass through.

ALTER TABLE purchase_items ADD COLUMN IF NOT EXISTS smart_list_hit boolean NOT NULL DEFAULT false;

-- The day's list of each user, rewritten by the daily run (workflow/smart_list).
CREATE TABLE IF NOT EXISTS smart_list_items (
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
    created_at       timestamptz NOT NULL DEFAULT now(),  -- = run time; checks after it belong to this list
    UNIQUE (user_id, key)
);

-- Items checked off by hand. They count as purchases until a receipt replaces them,
-- and live outside smart_list_items so the daily rewrite keeps them.
CREATE TABLE IF NOT EXISTS smart_list_checks (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id    uuid NOT NULL REFERENCES users (id),
    key        text NOT NULL,
    checked_at timestamptz NOT NULL DEFAULT now(),
    amount     numeric,  -- typical_amount at check time, in `measure`
    measure    text,
    warned     boolean NOT NULL DEFAULT false,  -- a daily run found no receipt sent after it
    dismissed  boolean NOT NULL DEFAULT false   -- "Não tenho a nota"
);
CREATE INDEX IF NOT EXISTS smart_list_checks_user_id_key_idx ON smart_list_checks (user_id, key);
