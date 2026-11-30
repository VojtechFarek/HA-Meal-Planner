-- 002_portable: recipes that can be taken to work (breakfasts on work days).
ALTER TABLE recipes ADD COLUMN portable INTEGER NOT NULL DEFAULT 0 CHECK (portable IN (0, 1));

UPDATE recipes SET portable = 1
WHERE source = 'seed' AND title IN ('Tvarohová miska s borůvkami a ořechy', 'Overnight oats se skyrem a jahodami');
