-- Our Lists — SQLite schema
-- Shapes follow the AnyList export as it actually is, not as it might ideally be.
-- Profiled from 2,104 recipes / 23,774 ingredients / 11,524 steps / 107 list items
-- / 183 meal-plan events on 2026-08-22.
--
-- Conventions:
--   * Text PKs hold the original AnyList UUIDs. 65 recipe names are duplicated and
--     names change on edit, so the id is the only safe key — and keeping the source
--     id makes re-importing the export idempotent instead of duplicating everything.
--     New rows created in this app get a fresh uuid4 hex in the same shape.
--   * Durations are INTEGER SECONDS, exactly as the source stores them (600 = 10 min,
--     verified against a recipe the AnyList UI displayed as "10 min"). Convert at the
--     view layer, never in storage.
--   * `position` columns carry explicit ordering. Ingredient and step order is
--     meaning-bearing and must never depend on insertion order or a sort.

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------- recipes ---
CREATE TABLE recipes (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    note          TEXT,                       -- 87% populated
    source_name   TEXT,                       -- 99% populated
    source_url    TEXT,                       -- 99% populated; the URL-import anchor
    rating        INTEGER NOT NULL DEFAULT 0  -- 0 = unrated (96% of rows)
                  CHECK (rating BETWEEN 0 AND 5),
    prep_seconds  INTEGER CHECK (prep_seconds IS NULL OR prep_seconds >= 0),
    cook_seconds  INTEGER CHECK (cook_seconds IS NULL OR cook_seconds >= 0),
    servings      TEXT,                       -- FREE TEXT: '6', '4 to 6 servings', '12 Servings'
    photo_file    TEXT,                       -- relative path, e.g. 'photos/<id>.jpg'; 98% have one
    created_at    TEXT NOT NULL,              -- ISO-8601
    updated_at    TEXT NOT NULL,
    source_id     TEXT                        -- provenance: 'anylist' for imported rows
);
CREATE INDEX idx_recipes_name ON recipes(name COLLATE NOCASE);
-- COVERING index for the library grid, which is the only page that reads all 2,104
-- rows. It carries the three columns the grid template uses, so that query is served
-- entirely from the index and never reads a table page. Added 2026-08-22 after
-- measuring the NAS: a slice of the recipes table not read recently cost ~1.0s
-- against ~0.03s warm, because a Synology reads it off a spinning disk. 244 KB on a
-- 12.7 MB database. Column ORDER matters - name first, because that is the sort.
CREATE INDEX idx_recipes_grid ON recipes(name COLLATE NOCASE, id, photo_file);

-- Ingredients keep BOTH the raw line and the parsed parts. The raw line is what the
-- source is sure about; quantity/name are its own parse and are wrong often enough
-- (105 rows have an empty name) that the raw text must survive as the fallback and
-- as what gets shown when a parse looks wrong.
CREATE TABLE ingredients (
    id        INTEGER PRIMARY KEY,
    recipe_id TEXT NOT NULL REFERENCES recipes(id) ON DELETE CASCADE,
    position  INTEGER NOT NULL,
    raw       TEXT NOT NULL,                  -- '2 pounds of skirt steak'
    quantity  TEXT,                           -- FREE TEXT: '2-3 tablespoons', '3 cloves'
    name      TEXT,
    note      TEXT,
    UNIQUE (recipe_id, position)
);
CREATE INDEX idx_ingredients_recipe ON ingredients(recipe_id);

CREATE TABLE steps (
    id        INTEGER PRIMARY KEY,
    recipe_id TEXT NOT NULL REFERENCES recipes(id) ON DELETE CASCADE,
    position  INTEGER NOT NULL,
    text      TEXT NOT NULL,
    UNIQUE (recipe_id, position)
);
CREATE INDEX idx_steps_recipe ON steps(recipe_id);

-- ------------------------------------------------------------ collections ---
-- Many-to-many is required, not optional: 1,015 recipes sit in more than one
-- collection and 53 sit in none.
CREATE TABLE collections (
    id       TEXT PRIMARY KEY,
    name     TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE recipe_collections (
    recipe_id     TEXT NOT NULL REFERENCES recipes(id)     ON DELETE CASCADE,
    collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
    position      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (recipe_id, collection_id)
);
CREATE INDEX idx_rc_collection ON recipe_collections(collection_id);

-- ------------------------------------------------------------------ lists ---
CREATE TABLE lists (
    id       TEXT PRIMARY KEY,
    name     TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    is_archived INTEGER NOT NULL DEFAULT 0 CHECK (is_archived IN (0,1)),
    -- 1 = a history list (the print queue): ticked items are kept with their date,
    -- never cleared in bulk or deleted. 0 = an ordinary shopping list.
    keep_history INTEGER NOT NULL DEFAULT 0 CHECK (keep_history IN (0,1))
);

-- Store-aisle categories. Their ORDER is the point: it decides the walking order
-- through the shop, which is the only thing that makes a phone list usable in-store.
CREATE TABLE categories (
    slug     TEXT PRIMARY KEY,               -- 'condiments-oils-and-salad-dressings'
    name     TEXT NOT NULL,                  -- 'Condiments, Oils & Salad Dressings'
    position INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE list_items (
    id            INTEGER PRIMARY KEY,
    list_id       TEXT NOT NULL REFERENCES lists(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    details       TEXT,
    quantity      TEXT,                       -- unused in the export; kept, the UI needs it
    category_slug TEXT REFERENCES categories(slug) ON DELETE SET NULL,
    checked       INTEGER NOT NULL DEFAULT 0 CHECK (checked IN (0,1)),
    position      INTEGER NOT NULL DEFAULT 0,
    -- provenance for "add recipe ingredients to a list": lets the UI group and undo
    from_recipe_id TEXT REFERENCES recipes(id) ON DELETE SET NULL,
    created_at    TEXT NOT NULL,
    -- when the item was ticked; NULL when unticked, or ticked before this column existed
    checked_at    TEXT,
    -- history lists: the event an item is printed for (NULL = general)
    event         TEXT
);
CREATE INDEX idx_items_list ON list_items(list_id, checked, position);

-- -------------------------------------------------------------- meal plan ---
-- Design decision: a simple WEEK VIEW, not AnyList's pinned calendar.
-- The table still stores a real date per event, so a calendar view remains possible
-- later without a migration — the week view is a query, not a storage decision.
CREATE TABLE meal_labels (
    name     TEXT PRIMARY KEY,               -- 'Dinner', 'Lunch', 'Breakfast', ...
    position INTEGER NOT NULL DEFAULT 0
);
-- `title` is ALWAYS populated — copied from the recipe name when an event is created
-- from a recipe, or typed directly. The recipe link is the optional half.
--
-- Why, and it was found by smoke-testing this schema rather than by reasoning: with
-- `title` nullable and a CHECK requiring one of the two, `ON DELETE SET NULL` on
-- recipe_id makes the CHECK fail, so DELETING A RECIPE THAT APPEARS ON THE MEAL PLAN
-- IS REFUSED OUTRIGHT. Denormalising the title fixes that and is the better model
-- regardless: this table is a six-year record of what was actually eaten, and
-- "we ate something on 2021-10-23, but the recipe is gone so the entry is now blank"
-- is worse than carrying a name that has outlived its recipe.
CREATE TABLE meal_events (
    id         TEXT PRIMARY KEY,
    date       TEXT NOT NULL,                -- ISO 'YYYY-MM-DD'
    recipe_id  TEXT REFERENCES recipes(id) ON DELETE SET NULL,
    title      TEXT NOT NULL,                -- snapshot; survives the recipe
    label      TEXT REFERENCES meal_labels(name) ON DELETE SET NULL,
    scale      REAL NOT NULL DEFAULT 1.0,
    position   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_events_date ON meal_events(date);

-- ----------------------------------------------------------------- search ---
-- 2,104 recipes is past the point where LIKE is acceptable. FTS5 over the fields
-- people actually search: title, ingredients, steps, source.
CREATE VIRTUAL TABLE recipes_fts USING fts5(
    name, ingredients, steps, source_name, note,
    content = '',                            -- external content, rebuilt by the importer
    tokenize = 'porter unicode61'
);

-- ------------------------------------------------------------------ meta ----
CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
-- seeded by the importer: schema_version, imported_at, source_export_date
