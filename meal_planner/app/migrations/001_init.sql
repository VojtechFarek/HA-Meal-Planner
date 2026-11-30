-- 001_init: initial schema. Migrations are append-only: never edit a shipped file.
-- The runner creates schema_version itself and wraps each file in a transaction.

CREATE TABLE persons (
    id                      INTEGER PRIMARY KEY,
    name                    TEXT    NOT NULL,
    daily_protein_target_g  INTEGER NOT NULL CHECK (daily_protein_target_g > 0),
    portion_factor          REAL    NOT NULL CHECK (portion_factor > 0)
);

INSERT INTO persons (id, name, daily_protein_target_g, portion_factor) VALUES
    (1, 'Osoba 1', 160, 1.2),
    (2, 'Osoba 2', 110, 0.8);

-- Household settings; missing keys fall back to defaults in code.
CREATE TABLE settings (
    key         TEXT PRIMARY KEY,
    value_json  TEXT NOT NULL
);

CREATE TABLE recipes (
    id                      INTEGER PRIMARY KEY,
    title                   TEXT    NOT NULL,
    meal_type               TEXT    NOT NULL CHECK (meal_type IN ('breakfast', 'main', 'snack')),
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
    updated_at              TEXT    NOT NULL
);
CREATE INDEX idx_recipes_type_status ON recipes (meal_type, status);

CREATE TABLE recipe_ingredients (
    id          INTEGER PRIMARY KEY,
    recipe_id   INTEGER NOT NULL REFERENCES recipes (id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    name        TEXT    NOT NULL,
    quantity    REAL    NOT NULL CHECK (quantity > 0),
    unit        TEXT    NOT NULL CHECK (unit IN ('g', 'ml', 'ks')),
    category    TEXT    NOT NULL CHECK (category IN (
                    'maso_ryby', 'mlecne_vejce', 'zelenina_ovoce', 'pecivo',
                    'trvanlive', 'mrazene', 'ostatni'))
);
CREATE INDEX idx_recipe_ingredients_recipe ON recipe_ingredients (recipe_id, position);

CREATE TABLE meal_slots (
    id                      INTEGER PRIMARY KEY,
    date                    TEXT    NOT NULL,
    slot_type               TEXT    NOT NULL CHECK (slot_type IN (
                                'breakfast', 'snack_am', 'lunch', 'snack_pm', 'dinner')),
    recipe_id               INTEGER REFERENCES recipes (id) ON DELETE SET NULL,
    batch_source_slot_id    INTEGER REFERENCES meal_slots (id) ON DELETE SET NULL,
    UNIQUE (date, slot_type)
);
CREATE INDEX idx_meal_slots_recipe ON meal_slots (recipe_id);
CREATE INDEX idx_meal_slots_batch_source ON meal_slots (batch_source_slot_id);

-- Names are stored normalized (lowercase, trimmed, single spaces).
CREATE TABLE brand_preferences (
    id                  INTEGER PRIMARY KEY,
    ingredient_name     TEXT NOT NULL UNIQUE,
    preferred_product   TEXT NOT NULL,
    note                TEXT NOT NULL DEFAULT ''
);

CREATE TABLE skip_staples (
    ingredient_name TEXT PRIMARY KEY
);

INSERT INTO skip_staples (ingredient_name) VALUES
    ('sůl'), ('pepř'), ('olivový olej'), ('olej'), ('voda'), ('cukr'),
    ('mletá paprika'), ('česnek sušený');

CREATE TABLE shopping_checks (
    week_start      TEXT    NOT NULL,
    ingredient_key  TEXT    NOT NULL,
    in_fridge       INTEGER NOT NULL DEFAULT 0 CHECK (in_fridge IN (0, 1)),
    PRIMARY KEY (week_start, ingredient_key)
);

CREATE TABLE orders (
    id          INTEGER PRIMARY KEY,
    ordered_at  TEXT NOT NULL,
    week_start  TEXT NOT NULL,
    export_text TEXT NOT NULL
);

CREATE TABLE order_items (
    id          INTEGER PRIMARY KEY,
    order_id    INTEGER NOT NULL REFERENCES orders (id) ON DELETE CASCADE,
    name        TEXT    NOT NULL,
    quantity    REAL    NOT NULL,
    unit        TEXT    NOT NULL CHECK (unit IN ('g', 'ml', 'ks')),
    category    TEXT    NOT NULL
);
CREATE INDEX idx_order_items_order ON order_items (order_id);
