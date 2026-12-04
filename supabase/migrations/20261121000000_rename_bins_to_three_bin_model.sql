-- ============================================================================
-- Sortyx 2.0 — Migrate bins to the three-bin model (glass_metal / recyclable /
-- non_recyclable) and backfill waste_events so `classification` and `category`
-- agree with the canonical categories used by the kiosk backend.
--
-- Idempotent: safe to re-run.
--
-- Run via Supabase SQL Editor or the Management API:
--   psql or Supabase Dashboard → SQL Editor → paste and run.
-- ============================================================================
-- ---------------------------------------------------------------------------
-- 1a. Relax the category check constraint on `bins` so the new canonical
--     values are accepted, then re-apply it over the final set.
-- ---------------------------------------------------------------------------

ALTER TABLE bins DROP CONSTRAINT IF EXISTS bins_category_check;

-- ---------------------------------------------------------------------------
-- 1. bins — rename categories/display names of the three physical bins.
--    Bin 1: plastic        → glass_metal  (Glass/Metal)
--    Bin 2: metal          → recyclable   (Recyclable)
--    Bin 3: non_recyclable → non_recyclable (unchanged)
-- ---------------------------------------------------------------------------
UPDATE bins
SET
  category = 'glass_metal',
  display_name = 'Glass/Metal',
  updated_at = now ()
WHERE
  bin_number = 1
  AND category <> 'glass_metal';

UPDATE bins
SET
  category = 'recyclable',
  display_name = 'Recyclable',
  updated_at = now ()
WHERE
  bin_number = 2
  AND category <> 'recyclable';

-- Bin 3 needs no change, but keep it idempotent in case display names drifted.
UPDATE bins
SET
  display_name = 'Non-Recyclable',
  updated_at = now ()
WHERE
  bin_number = 3
  AND display_name <> 'Non-Recyclable';

-- ---------------------------------------------------------------------------
-- 1a. Re-apply the category check constraint over the final value set.
-- ---------------------------------------------------------------------------

ALTER TABLE bins DROP CONSTRAINT IF EXISTS bins_category_check;

ALTER TABLE bins ADD CONSTRAINT bins_category_check
    CHECK (category IN ('glass_metal', 'recyclable', 'non_recyclable'));

-- ---------------------------------------------------------------------------
-- 2. waste_events — backfill historical rows onto the new categories.
--    Old category → new category:
--      plastic           → recyclable
--      food_waste/bio    → non_recyclable (3-bin model has no bio bin)
--      metal/glass       → glass_metal
--    Also normalise raw AI labels in `classification` (e.g. 'metal',
--    'GLASS-METAL', 'plastic') onto the canonical values.
-- ---------------------------------------------------------------------------
ALTER TABLE waste_events DROP CONSTRAINT IF EXISTS waste_events_category_check;

UPDATE waste_events
SET
  category = CASE lower(category)
    WHEN 'plastic' THEN 'recyclable'
    WHEN 'food_waste' THEN 'non_recyclable'
    WHEN 'bio' THEN 'non_recyclable'
    WHEN 'organic' THEN 'non_recyclable'
    WHEN 'metal' THEN 'glass_metal'
    WHEN 'glass' THEN 'glass_metal'
    ELSE category
  END,
  updated_at = now ()
WHERE
  category IS NOT NULL
  AND lower(category) IN (
    'plastic',
    'food_waste',
    'bio',
    'organic',
    'metal',
    'glass'
  );

UPDATE waste_events
SET
  classification = CASE lower(regexp_replace (classification, '[- ]', '_', 'g'))
    WHEN 'plastic' THEN 'recyclable'
    WHEN 'recyclable' THEN 'recyclable'
    WHEN 'paper' THEN 'recyclable'
    WHEN 'metal' THEN 'glass_metal'
    WHEN 'glass' THEN 'glass_metal'
    WHEN 'glass_metal' THEN 'glass_metal'
    WHEN 'food_waste' THEN 'non_recyclable'
    WHEN 'non_recyclable' THEN 'non_recyclable'
    WHEN 'trash' THEN 'non_recyclable'
    WHEN 'general' THEN 'non_recyclable'
    ELSE classification
  END
WHERE
  classification IS NOT NULL
  AND lower(regexp_replace (classification, '[- ]', '_', 'g')) IN (
    'plastic',
    'recyclable',
    'paper',
    'metal',
    'glass',
    'glass_metal',
    'food_waste',
    'non_recyclable',
    'trash',
    'general'
  );

ALTER TABLE waste_events ADD CONSTRAINT waste_events_category_check
    CHECK (category IN ('glass_metal', 'recyclable', 'non_recyclable'));

-- ---------------------------------------------------------------------------
-- 3. sensor_readings / bins — nothing to change: they reference bins.id,
--    which is unchanged by the renames above.
-- ---------------------------------------------------------------------------