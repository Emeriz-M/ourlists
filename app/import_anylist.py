# -*- coding: utf-8 -*-
"""Import the AnyList export archive into an Our Lists SQLite database.

    python import_anylist.py [--db data/ourlists.db] [--export ../export] [--force]

Refuses to run against an existing database unless --force, so it cannot silently
double-import. Verifies every count against the source JSON before committing, and
prints a report; any mismatch aborts the transaction and leaves no database behind.
"""
import argparse, io, json, os, sqlite3, sys, datetime, uuid

HERE = os.path.dirname(os.path.abspath(__file__))

# Store-walk order. `position` is a column precisely so this can be re-ordered in the
# app later - it decides the walking order through the shop, which is the only thing
# that makes the list usable while actually shopping.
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


def iso(epoch):
    """Export timestamps are Unix epoch SECONDS as floats (verified: 1579339099.07
    -> 2020-01-18). Store ISO-8601 UTC."""
    if epoch in (None, "", 0):
        return None
    return datetime.datetime.fromtimestamp(float(epoch), datetime.timezone.utc)\
                            .isoformat(timespec="seconds")


def load(export, name):
    return json.load(io.open(os.path.join(export, name), encoding="utf-8"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(HERE, "data", "ourlists.db"))
    ap.add_argument("--export", default=os.path.abspath(os.path.join(HERE, "..", "export")))
    ap.add_argument("--force", action="store_true", help="overwrite an existing database")
    a = ap.parse_args()

    if os.path.exists(a.db) and not a.force:
        print("ABORT: %s already exists. Re-importing would double-count.\n"
              "       Pass --force to replace it." % a.db)
        return 1
    os.makedirs(os.path.dirname(a.db), exist_ok=True)
    if os.path.exists(a.db):
        os.remove(a.db)

    recipes = load(a.export, "recipes.json")
    collections = load(a.export, "collections.json")
    lists = load(a.export, "lists.json")
    meals = load(a.export, "meal_plan.json")

    con = sqlite3.connect(a.db)
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript(io.open(os.path.join(HERE, "schema.sql"), encoding="utf-8").read())

    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    skipped = {"empty_meal_events": 0, "missing_photo_files": 0}

    # ---- categories & labels (seeded, order is ours) ----
    con.executemany("INSERT INTO categories(slug,name,position) VALUES(?,?,?)",
                    [(s, n, i) for i, (s, n) in enumerate(CATEGORY_ORDER)])
    con.executemany("INSERT INTO meal_labels(name,position) VALUES(?,?)",
                    [(n, i) for i, n in enumerate(LABEL_ORDER)])

    # ---- recipes ----
    photo_dir = os.path.join(a.export, "photos")
    for r in recipes:
        photo = None
        if r["photoIds"]:
            rel = "photos/%s.jpg" % r["photoIds"][0]
            if os.path.exists(os.path.join(a.export, rel)):
                photo = rel
            else:
                skipped["missing_photo_files"] += 1
        con.execute(
            "INSERT INTO recipes(id,name,note,source_name,source_url,rating,prep_seconds,"
            "cook_seconds,servings,photo_file,created_at,updated_at,source_id) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'anylist')",
            (r["id"], r["name"], r["note"] or None, r["sourceName"] or None,
             r["sourceUrl"] or None, r["rating"] or 0,
             r["prepTime"] or None, r["cookTime"] or None,
             r["servings"] or None, photo,
             iso(r.get("created")) or now, iso(r.get("modified")) or now))
        con.executemany(
            "INSERT INTO ingredients(recipe_id,position,raw,quantity,name,note) VALUES(?,?,?,?,?,?)",
            [(r["id"], i, ing["raw"], ing["quantity"] or None, ing["name"] or None,
              ing["note"] or None) for i, ing in enumerate(r["ingredients"])])
        con.executemany(
            "INSERT INTO steps(recipe_id,position,text) VALUES(?,?,?)",
            [(r["id"], i, s) for i, s in enumerate(r["steps"])])

    # ---- collections ----
    known = {r["id"] for r in recipes}
    for i, c in enumerate(collections):
        con.execute("INSERT INTO collections(id,name,position) VALUES(?,?,?)", (c["id"], c["name"], i))
        con.executemany("INSERT OR IGNORE INTO recipe_collections(recipe_id,collection_id,position) VALUES(?,?,?)",
                        [(rid, c["id"], j) for j, rid in enumerate(c["recipeIds"]) if rid in known])

    # ---- lists ----
    valid_cats = {s for s, _ in CATEGORY_ORDER}
    for i, l in enumerate(lists):
        con.execute("INSERT INTO lists(id,name,position) VALUES(?,?,?)", (l["id"], l["name"], i))
        for j, it in enumerate(l["items"]):
            cat = it["category"] if it["category"] in valid_cats else None
            con.execute("INSERT INTO list_items(list_id,name,details,quantity,category_slug,"
                        "checked,position,created_at) VALUES(?,?,?,?,?,?,?,?)",
                        (l["id"], it["name"], it["details"] or None, it["quantity"] or None,
                         cat, 1 if it["checked"] else 0, j, now))

    # ---- meal plan ----
    for e in meals:
        title = (e["recipeName"] or e["title"] or "").strip()
        if not title:
            skipped["empty_meal_events"] += 1   # 16 rows: a date, sometimes a label, nothing else
            continue
        label = (e["label"] or "").strip() or None   # source has 'Appetizers ' / 'Dessert ' with trailing spaces
        con.execute("INSERT INTO meal_events(id,date,recipe_id,title,label,scale) VALUES(?,?,?,?,?,?)",
                    (e["id"], e["date"], e["recipeId"] if e["recipeId"] in known else None,
                     title, label, e["scale"] or 1.0))

    # ---- search index ----
    con.execute("DELETE FROM recipes_fts")
    for r in recipes:
        con.execute("INSERT INTO recipes_fts(rowid,name,ingredients,steps,source_name,note) "
                    "VALUES((SELECT rowid FROM recipes WHERE id=?),?,?,?,?,?)",
                    (r["id"], r["name"],
                     " ".join(i["raw"] for i in r["ingredients"]),
                     " ".join(r["steps"]), r["sourceName"] or "", r["note"] or ""))

    con.executemany("INSERT INTO meta(key,value) VALUES(?,?)", [
        ("schema_version", "1"), ("imported_at", now),
        ("source", "AnyList export 2026-08-22"),
        ("skipped_empty_meal_events", str(skipped["empty_meal_events"])),
    ])

    # ---- verify BEFORE commit; any mismatch aborts and leaves no database ----
    def one(q): return con.execute(q).fetchone()[0]
    checks = [
        ("recipes",            one("SELECT COUNT(*) FROM recipes"),            len(recipes)),
        ("ingredients",        one("SELECT COUNT(*) FROM ingredients"),        sum(len(r["ingredients"]) for r in recipes)),
        ("steps",              one("SELECT COUNT(*) FROM steps"),              sum(len(r["steps"]) for r in recipes)),
        ("collections",        one("SELECT COUNT(*) FROM collections"),        len(collections)),
        ("collection members", one("SELECT COUNT(*) FROM recipe_collections"), sum(len([x for x in c["recipeIds"] if x in known]) for c in collections)),
        ("lists",              one("SELECT COUNT(*) FROM lists"),              len(lists)),
        ("list items",         one("SELECT COUNT(*) FROM list_items"),         sum(len(l["items"]) for l in lists)),
        ("meal events",        one("SELECT COUNT(*) FROM meal_events"),        len(meals) - skipped["empty_meal_events"]),
        ("fts rows",           one("SELECT COUNT(*) FROM recipes_fts"),        len(recipes)),
    ]
    bad = [c for c in checks if c[1] != c[2]]
    print("%-20s %8s %8s" % ("table", "in db", "in json"))
    for n, got, want in checks:
        print("%-20s %8d %8d  %s" % (n, got, want, "OK" if got == want else "MISMATCH"))
    print()
    print("skipped: %s" % skipped)
    # a control probe: the instrument must be able to fail
    probe = con.execute("SELECT COUNT(*) FROM recipes WHERE name='__no_such_recipe__'").fetchone()[0]
    print("control probe (expect 0): %d %s" % (probe, "OK" if probe == 0 else "FAIL"))

    if bad:
        con.rollback(); con.close(); os.remove(a.db)
        print("\nABORTED - counts do not round-trip: %s" % [b[0] for b in bad])
        return 1
    con.commit()
    print("\nimported OK -> %s (%.1f MB)" % (a.db, os.path.getsize(a.db) / 1048576))
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
