-- 005_ingredient_source: original wording of an imported amount that had to be
-- converted to g/ml/ks (e.g. "2 lžíce olivového oleje"). Empty for exact amounts.
ALTER TABLE recipe_ingredients ADD COLUMN source_text TEXT NOT NULL DEFAULT '';
