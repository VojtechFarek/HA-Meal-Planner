-- 006_also_meal_types: other meal types a recipe also fits, e.g. a yogurt bowl that is
-- a breakfast and a snack. JSON list of meal types; the primary one stays in meal_type.
ALTER TABLE recipes ADD COLUMN also_meal_types_json TEXT NOT NULL DEFAULT '[]';
