-- 003_light_dinner: new meal_type 'light' (cold/quick dinners).
-- SQLite cannot change a CHECK constraint, so the table is rebuilt. The runner
-- turns foreign keys off while migrating and runs foreign_key_check afterwards,
-- so ingredients and meal slots keep pointing at the same recipe ids.

CREATE TABLE recipes_new (
    id                      INTEGER PRIMARY KEY,
    title                   TEXT    NOT NULL,
    meal_type               TEXT    NOT NULL CHECK (meal_type IN ('breakfast', 'main', 'snack', 'light')),
    servings                INTEGER NOT NULL CHECK (servings > 0),
    prep_time_mins          INTEGER NOT NULL DEFAULT 0 CHECK (prep_time_mins >= 0),
    cook_time_mins          INTEGER NOT NULL DEFAULT 0 CHECK (cook_time_mins >= 0),
    protein_per_serving_g   REAL    NOT NULL DEFAULT 0 CHECK (protein_per_serving_g >= 0),
    calories_per_serving    INTEGER NOT NULL DEFAULT 0 CHECK (calories_per_serving >= 0),
    main_protein            TEXT    NOT NULL DEFAULT 'jine' CHECK (main_protein IN (
                                'kure', 'kruta', 'hovezi', 'veprove', 'ryba', 'vejce',
                                'mlecne', 'lusteniny', 'rostlinne', 'jine')),
    tags_json               TEXT    NOT NULL DEFAULT '[]',
    batch_friendly          INTEGER NOT NULL DEFAULT 0 CHECK (batch_friendly IN (0, 1)),
    instructions            TEXT    NOT NULL DEFAULT '',
    advance_prep_json       TEXT    NOT NULL DEFAULT '[]',
    notes                   TEXT    NOT NULL DEFAULT '',
    rating                  INTEGER CHECK (rating IS NULL OR rating BETWEEN 1 AND 5),
    is_favorite             INTEGER NOT NULL DEFAULT 0 CHECK (is_favorite IN (0, 1)),
    status                  TEXT    NOT NULL CHECK (status IN ('draft', 'saved')),
    source                  TEXT    NOT NULL CHECK (source IN ('seed', 'manual', 'ai')),
    created_at              TEXT    NOT NULL,
    updated_at              TEXT    NOT NULL,
    portable                INTEGER NOT NULL DEFAULT 0 CHECK (portable IN (0, 1))
);

INSERT INTO recipes_new (
    id, title, meal_type, servings, prep_time_mins, cook_time_mins, protein_per_serving_g,
    calories_per_serving, main_protein, tags_json, batch_friendly, instructions,
    advance_prep_json, notes, rating, is_favorite, status, source, created_at, updated_at, portable
)
SELECT
    id, title, meal_type, servings, prep_time_mins, cook_time_mins, protein_per_serving_g,
    calories_per_serving, main_protein, tags_json, batch_friendly, instructions,
    advance_prep_json, notes, rating, is_favorite, status, source, created_at, updated_at, portable
FROM recipes;

DROP TABLE recipes;
ALTER TABLE recipes_new RENAME TO recipes;
CREATE INDEX idx_recipes_type_status ON recipes (meal_type, status);

-- The protein split is now automatic (follows the dinner style) unless set by hand.
-- Forget the stored old default so existing installs become automatic too.
DELETE FROM settings
WHERE key = 'slot_protein_share'
  AND value_json = '{"breakfast": 0.25, "snack_am": 0.1, "lunch": 0.25, "snack_pm": 0.1, "dinner": 0.3}';
