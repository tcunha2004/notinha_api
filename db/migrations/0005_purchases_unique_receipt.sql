-- One purchase per user, store and receipt date/time: the database refuses a second save of the same
-- receipt, even when two uploads race (the app's SELECT check can't stop that).
-- NULL store or date (a "needs_review" purchase) never conflicts: only a complete receipt is identified.

-- The bug this fixes may already have left duplicates. Never delete the user's data silently: stop here.
DO $$
DECLARE n integer;
BEGIN
    SELECT count(*) INTO n FROM (
        SELECT 1 FROM purchases
        WHERE store_id IS NOT NULL AND purchased_at IS NOT NULL
        GROUP BY user_id, store_id, purchased_at HAVING count(*) > 1
    ) d;
    IF n > 0 THEN
        RAISE EXCEPTION
            '% duplicate purchases (same user, store and purchased_at) block the unique index. Keep one of each and delete the rest (purchase_items go with it), then run the migration again. List them: SELECT user_id, store_id, purchased_at, array_agg(id ORDER BY created_at) FROM purchases WHERE store_id IS NOT NULL AND purchased_at IS NOT NULL GROUP BY 1, 2, 3 HAVING count(*) > 1;', n;
    END IF;
END $$;

-- IF NOT EXISTS: a database adopted from the old schema.sql already has it.
CREATE UNIQUE INDEX IF NOT EXISTS purchases_receipt_idx ON purchases (user_id, store_id, purchased_at);
