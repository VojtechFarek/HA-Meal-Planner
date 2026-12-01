-- 004_hidden: "Nechceme" - recipes the household doesn't want planned any more.
-- Hidden recipes stay in the cookbook (and in past plans) but the generator and
-- the swap window skip them.
ALTER TABLE recipes ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0 CHECK (hidden IN (0, 1));
