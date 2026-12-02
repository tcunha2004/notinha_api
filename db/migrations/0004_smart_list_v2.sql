-- Lista Inteligente v2. IF NOT EXISTS: databases that ran the old upgrade_smart_list_v2.sql by hand pass through.

-- The item of the user's list each product name belongs to ("Café em pó" → "Café").
-- Decided once per name by the LLM (workflow/smart_list/nodes/group_names) and kept.
CREATE TABLE IF NOT EXISTS smart_list_names (
    user_id   uuid NOT NULL REFERENCES users (id),
    name_key  text NOT NULL,  -- product name normalized (brand_key)
    item_key  text NOT NULL,  -- item name normalized (brand_key) = smart_list_items.key
    item_name text NOT NULL,  -- item name for display
    PRIMARY KEY (user_id, name_key)
);
