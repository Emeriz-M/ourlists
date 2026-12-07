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
        sql = re.sub(r",\s*--[^\n]*\n\s*checked_at\s+TEXT", "", sql)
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
added1 = db.ensure_history_columns(DB)
added2 = db.ensure_history_columns(DB)
check("migration adds both columns", sorted(added1) == ["list_items.checked_at", "lists.keep_history"])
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
check("shopping list page unchanged in shape (category select, no Printed)",
      "Category" in shop and "Printed" not in shop)

# 6. import: classification and a real write into a fresh db
sample = ["Cats - DONE", "Bag - DOESNT WORK", "", "===", "FOR Fair", "===", "Nutcracker:",
          "3 - Green legs", "Owl - blue -", "", "", "Loose item"]
c = ipl.classify(sample)
fates = [x[1] for x in c]
check("import classifies each line", fates == ["printed", "open", "blank", "sep", "header", "sep",
                                               "header", "open", "open", "blank", "blank", "open"])
check("number-led line stays whole and tagged", c[7][2] == "3 - Green legs" and c[7][3] == "[Nutcracker]")
check("trailing dash dropped from notes", c[8][2] == "Owl" and c[8][3] == "[Nutcracker] blue")
check("two blank lines end a section", c[11][3] is None)
fresh()
con = sqlite3.connect(DB); con.execute("DELETE FROM lists WHERE id='prn'"); con.commit(); con.close()
src = os.path.join(TMP, "list.txt")
open(src, "w", encoding="utf-8").write("\n".join(sample))
ipl.main(["x", src, "--apply"])
got = rows("""SELECT SUM(li.checked=1), SUM(li.checked=0), MAX(l.keep_history) FROM list_items li
              JOIN lists l ON l.id=li.list_id WHERE l.name='To print'""")[0]
check("import writes 1 printed and 4 open into a history list", tuple(got) == (1, 4, 1))
try:
    ipl.main(["x", src, "--apply"])
    check("import refuses a second run", False)
except SystemExit as e:
    check("import refuses a second run", "already exists" in str(e))

# 7. control: this must fail, proving FAIL is reported
check("CONTROL (expected to fail)", False)

shutil.rmtree(TMP, ignore_errors=True)
fails = [n for n, ok in RESULTS if not ok]
print("\n%d checks, %d failed: %s" % (len(RESULTS), len(fails), fails))
sys.exit(0 if fails == ["CONTROL (expected to fail)"] else 1)
