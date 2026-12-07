# -*- coding: utf-8 -*-
"""Tests for the print-history list (HL-M130). Run: python -I tests/test_print_history.py

Each test builds a fresh SQLite database from app/schema.sql in a temp folder, so the
real database is never touched. Includes a control that must FAIL, so a harness that
silently passes everything is caught.
"""
import os, sqlite3, sys, tempfile, shutil, re

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, "..", "app")
sys.path.insert(0, APP)
TMP = tempfile.mkdtemp(prefix="ourlists_test_")
DB = os.path.join(TMP, "t.db")
os.environ["OURLISTS_DB"] = DB

import db  # noqa: E402
db.DB_PATH = DB
import app as appmod  # noqa: E402
import import_print_list as ipl  # noqa: E402

RESULTS = []


def check(name, cond):
    RESULTS.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name)


def fresh(with_history_columns=True):
    if os.path.exists(DB):
        os.remove(DB)
    con = sqlite3.connect(DB)
    sql = open(os.path.join(APP, "schema.sql"), encoding="utf-8").read()
    if not with_history_columns:
        # the pre-HL-M130 shape: strip both new columns from the DDL
        sql = re.sub(r",\s*--[^\n]*\n\s*--[^\n]*\n\s*keep_history[^\n]*", "", sql)
        sql = re.sub(r",\s*--[^\n]*\n\s*checked_at\s+TEXT,\s*--[^\n]*\n\s*event\s+TEXT", "", sql)
    con.executescript(sql)
    con.execute("INSERT INTO lists(id,name,position) VALUES('shop','Groceries',1)")
    if with_history_columns:
        con.execute("INSERT INTO lists(id,name,position,keep_history) VALUES('prn','To print',2,1)")
    con.commit()
    con.close()


def cols(table):
    con = sqlite3.connect(DB)
    try:
        return {r[1] for r in con.execute("PRAGMA table_info(%s)" % table)}
    finally:
        con.close()


def rows(sql, *a):
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    try:
        return con.execute(sql, a).fetchall()
    finally:
        con.close()


client = appmod.app.test_client()

# 1. migration adds both columns to an old database, and is a no-op the second time
fresh(with_history_columns=False)
check("old db lacks checked_at", "checked_at" not in cols("list_items"))
check("old db lacks keep_history", "keep_history" not in cols("lists"))
check("old db lacks event", "event" not in cols("list_items"))
added1 = db.ensure_history_columns(DB)
added2 = db.ensure_history_columns(DB)
check("migration adds all three columns",
      sorted(added1) == ["list_items.checked_at", "list_items.event", "lists.keep_history"])
check("migration second run adds nothing", added2 == [])
check("existing list survives migration with keep_history 0",
      rows("SELECT keep_history FROM lists WHERE id='shop'")[0][0] == 0)

# 2. ticking records the date; unticking clears it (shopping list too)
fresh()
client.post("/list/shop/add", data={"name": "milk"})
iid = rows("SELECT id FROM list_items WHERE name='milk'")[0][0]
client.post("/item/%d/toggle" % iid)
r = rows("SELECT checked, checked_at FROM list_items WHERE id=?", iid)[0]
check("tick sets checked and a date", r[0] == 1 and r[1] and len(r[1]) >= 19)
client.post("/item/%d/toggle" % iid)
r = rows("SELECT checked, checked_at FROM list_items WHERE id=?", iid)[0]
check("untick clears the date", r[0] == 0 and r[1] is None)

# 3. clear-checked still works on a shopping list
client.post("/item/%d/toggle" % iid)
client.post("/list/shop/clear-checked")
check("clear-checked deletes on a shopping list", not rows("SELECT 1 FROM list_items WHERE id=?", iid))

# 4. on a history list: clear refuses, delete of a printed item refuses, open delete works
client.post("/list/prn/add", data={"name": "kraken", "details": "steampunk"})
client.post("/list/prn/add", data={"name": "typo"})
k = rows("SELECT id, details FROM list_items WHERE name='kraken'")[0]
t = rows("SELECT id FROM list_items WHERE name='typo'")[0][0]
check("history add keeps notes in details", k[1] == "steampunk")
client.post("/item/%d/toggle" % k[0])
client.post("/list/prn/clear-checked")
check("clear-checked refuses on a history list", rows("SELECT 1 FROM list_items WHERE id=?", k[0]))
client.post("/item/%d/delete" % k[0])
check("delete refuses a printed item", rows("SELECT 1 FROM list_items WHERE id=?", k[0]))
client.post("/item/%d/delete" % t)
check("delete works on an open item", not rows("SELECT 1 FROM list_items WHERE id=?", t))

# 5. pages render
page = client.get("/list/prn").get_data(as_text=True)
check("history list page shows Printed and the History link", "Printed (1)" in page and "History: all 1 printed" in page)
check("history list page has no Clear button", "Clear 1 checked" not in page)
hist = client.get("/list/prn/history").get_data(as_text=True)
check("history page lists the item under its month", "kraken" in hist and re.search(r"\d{4}-\d{2}", hist))
check("history filter excludes non-matches", "kraken" not in client.get("/list/prn/history?q=zzz").get_data(as_text=True))
check("history page 404s on a shopping list", client.get("/list/shop/history").status_code == 404)
shop = client.get("/list/shop").get_data(as_text=True)
check("shopping list page unchanged in shape (category select, no Printed, no Event field)",
      "Category" in shop and "Printed" not in shop and 'name="event"' not in shop)

# 5b. events: add with an event; open items group General first, then by event
client.post("/list/prn/add", data={"name": "falcon"})
client.post("/list/prn/add", data={"name": "pig", "event": "Nutcracker"})
client.post("/list/prn/add", data={"name": "bat", "event": "Akshan"})
check("event stored on add", rows("SELECT event FROM list_items WHERE name='pig'")[0][0] == "Nutcracker")
check("blank event stored as NULL", rows("SELECT event FROM list_items WHERE name='falcon'")[0][0] is None)
page = client.get("/list/prn").get_data(as_text=True)
pos = [page.find('<div class="cat">%s</div>' % g) for g in ("General", "Nutcracker", "Akshan")]
check("groups shown General, then events in order added", -1 not in pos and pos == sorted(pos))
check("event suggestions offered", '<option value="Nutcracker">' in page)
check("history filter matches the event", "kraken" not in client.get("/list/prn/history?q=Nutcracker").get_data(as_text=True))

# 6. import: classification and a real write into a fresh db
sample = ["Cats - DONE", "Bag - DOESNT WORK", "", "===", "FOR Fair", "===", "Old owl", "Older owl",
          "===", "GENERAL", "===", "Falcon - 2", "", "Nutcracker:", "3 - Green legs", "Owl - blue -",
          "", "", "Pig", "Akshan:", "Bat frame"]
c = ipl.classify(sample)
fates = [x[1] for x in c]
check("import classifies each line", fates == ["printed", "printed", "blank", "sep", "header", "sep",
                                               "printed", "printed", "sep", "boundary", "sep", "open", "blank",
                                               "header", "open", "open", "blank", "blank", "open",
                                               "header", "open"])
check("above GENERAL a non-DONE line is history with its note", c[1][2] == "Bag" and c[1][3] == "DOESNT WORK")
check("below GENERAL before a subdivider is general", c[11][4] is None and c[11][2] == "Falcon")
check("number-led line stays whole, under its event", c[14][2] == "3 - Green legs" and c[14][4] == "Nutcracker")
check("trailing dash dropped from notes", c[15][2] == "Owl" and c[15][3] == "blue")
check("an event runs to the next subdivider, across blank lines", c[18][4] == "Nutcracker")
check("next subdivider starts a new event", c[20][4] == "Akshan")
try:
    ipl.classify(["Cats - DONE", "Pig"])
    check("no GENERAL banner stops the import", False)
except SystemExit as e:
    check("no GENERAL banner stops the import", "GENERAL" in str(e))
fresh()
con = sqlite3.connect(DB); con.execute("DELETE FROM lists WHERE id='prn'"); con.commit(); con.close()
src = os.path.join(TMP, "list.txt")
open(src, "w", encoding="utf-8").write("\n".join(sample))
ipl.main(["x", src, "--apply"])
got = rows("""SELECT SUM(li.checked=1), SUM(li.checked=0), MAX(l.keep_history) FROM list_items li
              JOIN lists l ON l.id=li.list_id WHERE l.name='To print'""")[0]
check("import writes 4 printed and 5 open into a history list", tuple(got) == (4, 5, 1))
check("import stores events", rows("SELECT COUNT(*) FROM list_items WHERE event='Nutcracker'")[0][0] == 3)
try:
    ipl.main(["x", src, "--apply"])
    check("import refuses a second run without --replace", False)
except SystemExit as e:
    check("import refuses a second run without --replace", "already exists" in str(e))
ipl.main(["x", src, "--apply", "--replace"])
check("--replace leaves exactly one To print list with the same counts",
      rows("SELECT COUNT(*) FROM lists WHERE name='To print'")[0][0] == 1 and
      tuple(rows("""SELECT SUM(li.checked=1), SUM(li.checked=0) FROM list_items li JOIN lists l
                    ON l.id=li.list_id WHERE l.name='To print'""")[0]) == (4, 5))
lid = rows("SELECT id FROM lists WHERE name='To print'")[0][0]
check("import records its counts in meta", rows("SELECT value FROM meta WHERE key=?", "print_import:" + lid)[0][0] == "4,5")


def replace_refused(label):
    try:
        ipl.main(["x", src, "--apply", "--replace"])
        check(label, False)
    except SystemExit as e:
        check(label, "changed since its import" in str(e))


# an untick of an imported printed item leaves no date, so only the recorded counts catch it
cats = rows("SELECT id FROM list_items WHERE list_id=? AND name='Cats'", lid)[0][0]
con = sqlite3.connect(DB); con.execute("UPDATE list_items SET checked=0 WHERE id=?", (cats,)); con.commit(); con.close()
replace_refused("--replace refuses after an untick (counts differ)")
con = sqlite3.connect(DB); con.execute("UPDATE list_items SET checked=1 WHERE id=?", (cats,)); con.commit(); con.close()
client.post("/list/%s/add" % lid, data={"name": "new since import"})   # same second as the import
replace_refused("--replace refuses after an add, even in the import's second")
check("refused --replace changed nothing",
      rows("SELECT COUNT(*) FROM list_items WHERE name='new since import'")[0][0] == 1)
client.post("/item/%d/toggle" % rows("SELECT id FROM list_items WHERE name='new since import'")[0][0])
replace_refused("--replace refuses after a tick")
# a list from an import that recorded no counts (the first live import) still replaces when untouched
fresh()
con = sqlite3.connect(DB); con.execute("DELETE FROM lists WHERE id='prn'"); con.commit(); con.close()
ipl.main(["x", src, "--apply"])
con = sqlite3.connect(DB); con.execute("DELETE FROM meta WHERE key LIKE 'print_import:%'"); con.commit(); con.close()
ipl.main(["x", src, "--apply", "--replace"])
check("--replace works on an untouched list with no recorded counts",
      rows("SELECT COUNT(*) FROM lists WHERE name='To print'")[0][0] == 1)

# 8. edit and reorder
fresh()
for nm, ev in [("a", None), ("b", None), ("c", None), ("d", None), ("n1", "Nut"), ("n2", "Nut")]:
    client.post("/list/prn/add", data={"name": nm, "event": ev or ""})
ID = {r[0]: r[1] for r in rows("SELECT name, id FROM list_items WHERE list_id='prn'")}


def order(ev=None):
    sql = "SELECT name FROM list_items WHERE list_id='prn' AND checked=0 AND event IS ? ORDER BY position, id"
    return [r[0] for r in rows(sql, ev)]


page = client.get("/list/prn").get_data(as_text=True)
check("list rows carry an edit button", page.count('aria-label="Edit"') == 6)
ed = client.get("/item/%d/edit" % ID["c"]).get_data(as_text=True)
check("edit page shows fields and position", 'name="event"' in ed and "Position 3 of 4 in General" in ed)
client.post("/item/%d/move" % ID["c"], data={"to": "top"})
check("move to top", order() == ["c", "a", "b", "d"])
client.post("/item/%d/move" % ID["a"], data={"to": "bottom"})
check("move to bottom", order() == ["c", "b", "d", "a"])
client.post("/item/%d/move" % ID["d"], data={"to": "up"})
check("move up", order() == ["c", "d", "b", "a"])
client.post("/item/%d/move" % ID["c"], data={"to": "down"})
check("move down", order() == ["d", "c", "b", "a"])
client.post("/item/%d/move" % ID["d"], data={"to": "up"})
check("up at the top stays put", order() == ["d", "c", "b", "a"])
check("other group untouched by moves", order("Nut") == ["n1", "n2"])
page = client.get("/list/prn").get_data(as_text=True)
check("list page shows the new order", page.find(">d<") < page.find(">c<") < page.find(">b<") < page.find(">a<")
      or [m for m in re.findall(r"<span>(\w+)", page) if m in "abcd"][:4] == ["d", "c", "b", "a"])
client.post("/item/%d/edit" % ID["b"], data={"name": "b2", "details": "red", "event": "Nut"})
r = rows("SELECT name, details, event FROM list_items WHERE id=?", ID["b"])[0]
check("edit saves name, notes and event", tuple(r) == ("b2", "red", "Nut"))
check("changed event lands at the bottom of the new group", order("Nut") == ["n1", "n2", "b2"])
client.post("/item/%d/toggle" % ID["a"])
before = rows("SELECT checked, checked_at FROM list_items WHERE id=?", ID["a"])[0]
client.post("/item/%d/edit" % ID["a"], data={"name": "a", "details": "added after printing", "event": ""})
after = rows("SELECT checked, checked_at, details FROM list_items WHERE id=?", ID["a"])[0]
check("editing a printed item keeps its tick and date", tuple(after[:2]) == tuple(before) and after[2] == "added after printing")
check("a printed item cannot be moved", client.post("/item/%d/move" % ID["a"], data={"to": "top"}).status_code == 400)
client.post("/item/%d/edit" % ID["d"], data={"name": "  ", "details": "x"})
check("blank name refused, nothing changed", rows("SELECT name, details FROM list_items WHERE id=?", ID["d"])[0][0] == "d")
check("bad move target refused", client.post("/item/%d/move" % ID["d"], data={"to": "sideways"}).status_code == 400)
# shopping list: edit category, reorder within the category
client.post("/list/shop/add", data={"name": "x1"}); client.post("/list/shop/add", data={"name": "x2"})
x2 = rows("SELECT id FROM list_items WHERE name='x2'")[0][0]
client.post("/item/%d/move" % x2, data={"to": "top"})
check("shopping list reorders within its group",
      [r[0] for r in rows("SELECT name FROM list_items WHERE list_id='shop' ORDER BY position")] == ["x2", "x1"])
ed = client.get("/item/%d/edit" % x2).get_data(as_text=True)
check("shopping edit page offers category, not event", 'name="category"' in ed and 'name="event"' not in ed)

# 7. control: this must fail, proving FAIL is reported
check("CONTROL (expected to fail)", False)

shutil.rmtree(TMP, ignore_errors=True)
fails = [n for n, ok in RESULTS if not ok]
print("\n%d checks, %d failed: %s" % (len(RESULTS), len(fails), fails))
sys.exit(0 if fails == ["CONTROL (expected to fail)"] else 1)
