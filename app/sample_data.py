# -*- coding: utf-8 -*-
"""Seed an Our Lists database with a handful of sample items.

    python sample_data.py [--db data/ourlists.db]

For trying the app without an AnyList export: six recipes, two collections, one
shopping list, and a meal plan for the current week. Refuses to run against an
existing database, so it cannot silently double-seed - delete the file first if
you really want a fresh start.

Everything here follows the same conventions as import_anylist.py: text PKs are
uuid4 hex, durations are integer seconds, position columns carry ordering, and
the contentless FTS index is rebuilt from the same values the tables hold.
"""
import argparse, datetime, io, os, sqlite3, sys, uuid

HERE = os.path.dirname(os.path.abspath(__file__))

CATEGORY_ORDER = [
    ("produce", "Produce"),
    ("bakery", "Bakery"),
    ("deli", "Deli"),
    ("meat", "Meat & Seafood"),
    ("dairy", "Dairy & Eggs"),
    ("frozen-foods", "Frozen Foods"),
    ("soups-and-canned-goods", "Soups & Canned Goods"),
    ("grains-pasta-and-side-dishes", "Grains, Pasta & Sides"),
    ("condiments-oils-and-salad-dressings", "Condiments, Oils & Dressings"),
    ("cooking-and-baking", "Cooking & Baking"),
    ("snacks-cookies-and-candy", "Snacks, Cookies & Candy"),
    ("beverages", "Beverages"),
    ("household-and-cleaning", "Household & Cleaning"),
    ("other", "Other"),
]
LABEL_ORDER = ["Breakfast", "Lunch", "Dinner", "Appetizers", "Dessert"]

# name, rating, prep_s, cook_s, servings, note, ingredients [(raw, qty, name)], steps
RECIPES = [
    ("Buttermilk Pancakes", 5, 600, 900, "4", "Double the batch and freeze the extras.",
     [("2 cups all-purpose flour", "2 cups", "all-purpose flour"),
      ("2 tablespoons sugar", "2 tablespoons", "sugar"),
      ("2 teaspoons baking powder", "2 teaspoons", "baking powder"),
      ("1/2 teaspoon baking soda", "1/2 teaspoon", "baking soda"),
      ("2 cups buttermilk", "2 cups", "buttermilk"),
      ("2 large eggs", "2", "eggs"),
      ("3 tablespoons melted butter", "3 tablespoons", "butter")],
     ["Whisk the dry ingredients together in a large bowl.",
      "Whisk the buttermilk, eggs, and butter in a second bowl, then fold into the dry mix. Lumps are fine.",
      "Cook on a buttered griddle over medium heat until bubbles form, then flip.",
      "Hold finished pancakes in a warm oven while the rest cook."]),
    ("Spaghetti Aglio e Olio", 4, 300, 900, "2 to 3", None,
     [("1 pound spaghetti", "1 pound", "spaghetti"),
      ("6 cloves garlic, thinly sliced", "6 cloves", "garlic"),
      ("1/2 cup olive oil", "1/2 cup", "olive oil"),
      ("1/2 teaspoon red pepper flakes", "1/2 teaspoon", "red pepper flakes"),
      ("1/2 cup chopped parsley", "1/2 cup", "parsley"),
      ("Grated parmesan, to serve", None, "parmesan")],
     ["Cook the spaghetti in well-salted water until just short of al dente. Reserve a cup of pasta water.",
      "Meanwhile, warm the oil and garlic in a wide pan over medium-low heat until the garlic is pale gold.",
      "Add the pepper flakes, then the drained pasta and a splash of pasta water. Toss until glossy.",
      "Finish with parsley and parmesan."]),
    ("Chicken Noodle Soup", 5, 900, 2400, "6", "Even better the next day.",
     [("1 tablespoon olive oil", "1 tablespoon", "olive oil"),
      ("1 onion, diced", "1", "onion"),
      ("3 carrots, sliced", "3", "carrots"),
      ("3 celery stalks, sliced", "3", "celery"),
      ("8 cups chicken stock", "8 cups", "chicken stock"),
      ("2 cups shredded cooked chicken", "2 cups", "cooked chicken"),
      ("2 cups egg noodles", "2 cups", "egg noodles"),
      ("Salt and pepper to taste", None, "salt and pepper")],
     ["Soften the onion, carrots, and celery in the oil over medium heat, about 8 minutes.",
      "Add the stock and bring to a simmer.",
      "Add the noodles and cook until tender, then stir in the chicken.",
      "Season and serve hot."]),
    ("Guacamole", 4, 600, None, "4 as a dip", None,
     [("3 ripe avocados", "3", "avocados"),
      ("1 lime, juiced", "1", "lime"),
      ("1/4 cup finely diced onion", "1/4 cup", "onion"),
      ("1 Roma tomato, diced", "1", "tomato"),
      ("1/4 cup chopped cilantro", "1/4 cup", "cilantro"),
      ("Salt to taste", None, "salt")],
     ["Mash the avocados with the lime juice, leaving some texture.",
      "Fold in the onion, tomato, and cilantro.",
      "Season with salt and serve immediately."]),
    ("Banana Bread", 5, 900, 3600, "1 loaf", "Use the blackest bananas you have.",
     [("3 very ripe bananas", "3", "bananas"),
      ("1/3 cup melted butter", "1/3 cup", "butter"),
      ("3/4 cup sugar", "3/4 cup", "sugar"),
      ("1 large egg", "1", "egg"),
      ("1 teaspoon vanilla extract", "1 teaspoon", "vanilla extract"),
      ("1 teaspoon baking soda", "1 teaspoon", "baking soda"),
      ("1 1/2 cups all-purpose flour", "1 1/2 cups", "all-purpose flour")],
     ["Heat the oven to 350 F and butter a loaf pan.",
      "Mash the bananas, then stir in the butter, sugar, egg, and vanilla.",
      "Stir in the baking soda and flour until just combined.",
      "Bake 55 to 60 minutes, until a skewer comes out clean. Cool before slicing."]),
    ("Greek Salad", 3, 900, None, "4", None,
     [("4 tomatoes, cut in wedges", "4", "tomatoes"),
      ("1 cucumber, sliced thick", "1", "cucumber"),
      ("1/2 red onion, thinly sliced", "1/2", "red onion"),
      ("1/2 cup kalamata olives", "1/2 cup", "kalamata olives"),
      ("4 ounces feta, in slabs", "4 ounces", "feta"),
      ("3 tablespoons olive oil", "3 tablespoons", "olive oil"),
      ("1 teaspoon dried oregano", "1 teaspoon", "oregano")],
     ["Toss the tomatoes, cucumber, onion, and olives with the oil.",
      "Top with the feta, sprinkle with oregano, and serve."]),
]

COLLECTIONS = [
    ("Weeknight Dinners", ["Spaghetti Aglio e Olio", "Chicken Noodle Soup", "Greek Salad"]),
    ("Baking", ["Buttermilk Pancakes", "Banana Bread"]),
]

# name, details, category_slug, checked
LIST_ITEMS = [
    ("Avocados", "3, ripe", "produce", 0),
    ("Limes", None, "produce", 0),
    ("Cilantro", "1 bunch", "produce", 1),
    ("Spaghetti", "1 pound", "grains-pasta-and-side-dishes", 0),
    ("Parmesan", None, "dairy", 0),
    ("Buttermilk", "1 quart", "dairy", 0),
    ("Chicken stock", "2 cartons", "soups-and-canned-goods", 0),
    ("Olive oil", None, "condiments-oils-and-salad-dressings", 1),
    ("Paper towels", None, "household-and-cleaning", 0),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(HERE, "data", "ourlists.db"))
    a = ap.parse_args()

    if os.path.exists(a.db):
        print("ABORT: %s already exists. Seeding it again would double-count.\n"
              "       Delete the file first if you want a fresh sample database." % a.db)
        return 1
    os.makedirs(os.path.dirname(a.db), exist_ok=True)

    con = sqlite3.connect(a.db)
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript(io.open(os.path.join(HERE, "schema.sql"), encoding="utf-8").read())

    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")

    con.executemany("INSERT INTO categories(slug,name,position) VALUES(?,?,?)",
                    [(s, n, i) for i, (s, n) in enumerate(CATEGORY_ORDER)])
    con.executemany("INSERT INTO meal_labels(name,position) VALUES(?,?)",
                    [(n, i) for i, n in enumerate(LABEL_ORDER)])

    ids = {}
    for name, rating, prep, cook, servings, note, ings, steps in RECIPES:
        rid = uuid.uuid4().hex
        ids[name] = rid
        con.execute(
            "INSERT INTO recipes(id,name,note,source_name,source_url,rating,prep_seconds,"
            "cook_seconds,servings,photo_file,created_at,updated_at,source_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,NULL,?,?,'sample')",
            (rid, name, note, "Sample data", None, rating, prep, cook, servings, now, now))
        con.executemany(
            "INSERT INTO ingredients(recipe_id,position,raw,quantity,name,note) VALUES(?,?,?,?,?,NULL)",
            [(rid, i, raw, qty, iname) for i, (raw, qty, iname) in enumerate(ings)])
        con.executemany(
            "INSERT INTO steps(recipe_id,position,text) VALUES(?,?,?)",
            [(rid, i, s) for i, s in enumerate(steps)])

    for pos, (cname, members) in enumerate(COLLECTIONS):
        cid = uuid.uuid4().hex
        con.execute("INSERT INTO collections(id,name,position) VALUES(?,?,?)", (cid, cname, pos))
        con.executemany("INSERT INTO recipe_collections(recipe_id,collection_id,position) VALUES(?,?,?)",
                        [(ids[m], cid, j) for j, m in enumerate(members)])

    list_id = uuid.uuid4().hex
    con.execute("INSERT INTO lists(id,name,position) VALUES(?,?,0)", (list_id, "Groceries"))
    valid = {s for s, _ in CATEGORY_ORDER}
    for j, (iname, details, cat, checked) in enumerate(LIST_ITEMS):
        con.execute("INSERT INTO list_items(list_id,name,details,quantity,category_slug,"
                    "checked,position,created_at) VALUES(?,?,?,NULL,?,?,?,?)",
                    (list_id, iname, details, cat if cat in valid else None, checked, j, now))

    # A meal plan for the CURRENT week, whenever the script is run, so /plan has
    # something to show. Monday-anchored, matching the app's week view.
    monday = datetime.date.today() - datetime.timedelta(days=datetime.date.today().weekday())
    plan = [(0, "Buttermilk Pancakes", "Breakfast"), (1, "Greek Salad", "Lunch"),
            (2, "Spaghetti Aglio e Olio", "Dinner"), (4, "Chicken Noodle Soup", "Dinner"),
            (5, "Guacamole", "Appetizers"), (6, "Banana Bread", "Dessert")]
    for offset, rname, label in plan:
        con.execute("INSERT INTO meal_events(id,date,recipe_id,title,label,scale) VALUES(?,?,?,?,?,1.0)",
                    (uuid.uuid4().hex, (monday + datetime.timedelta(days=offset)).isoformat(),
                     ids[rname], rname, label))

    # Contentless FTS: hand the index the same values the tables hold.
    for name, rating, prep, cook, servings, note, ings, steps in RECIPES:
        con.execute("INSERT INTO recipes_fts(rowid,name,ingredients,steps,source_name,note) "
                    "VALUES((SELECT rowid FROM recipes WHERE id=?),?,?,?,?,?)",
                    (ids[name], name, " ".join(raw for raw, _, _ in ings),
                     " ".join(steps), "Sample data", note or ""))

    con.executemany("INSERT INTO meta(key,value) VALUES(?,?)", [
        ("schema_version", "1"), ("imported_at", now), ("source", "sample_data.py")])

    # ---- verify BEFORE commit; any mismatch aborts and leaves no database ----
    def one(q): return con.execute(q).fetchone()[0]
    checks = [
        ("recipes",     one("SELECT COUNT(*) FROM recipes"),            len(RECIPES)),
        ("ingredients", one("SELECT COUNT(*) FROM ingredients"),        sum(len(r[6]) for r in RECIPES)),
        ("steps",       one("SELECT COUNT(*) FROM steps"),              sum(len(r[7]) for r in RECIPES)),
        ("collections", one("SELECT COUNT(*) FROM collections"),        len(COLLECTIONS)),
        ("members",     one("SELECT COUNT(*) FROM recipe_collections"), sum(len(c[1]) for c in COLLECTIONS)),
        ("list items",  one("SELECT COUNT(*) FROM list_items"),         len(LIST_ITEMS)),
        ("meal events", one("SELECT COUNT(*) FROM meal_events"),        len(plan)),
        ("fts rows",    one("SELECT COUNT(*) FROM recipes_fts"),        len(RECIPES)),
    ]
    bad = [c for c in checks if c[1] != c[2]]
    for n, got, want in checks:
        print("%-12s %4d %4d  %s" % (n, got, want, "OK" if got == want else "MISMATCH"))
    probe = con.execute("SELECT COUNT(*) FROM recipes WHERE name='__no_such_recipe__'").fetchone()[0]
    print("control probe (expect 0): %d %s" % (probe, "OK" if probe == 0 else "FAIL"))

    if bad:
        con.rollback(); con.close(); os.remove(a.db)
        print("\nABORTED - counts do not round-trip: %s" % [b[0] for b in bad])
        return 1
    con.commit(); con.close()
    print("\nseeded OK -> %s" % a.db)
    return 0


if __name__ == "__main__":
    sys.exit(main())
