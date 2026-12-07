# -*- coding: utf-8 -*-
"""SQLite access for Our Lists. One connection per request, rows as dicts."""
import os, sqlite3
from contextlib import contextmanager
from flask import g

DB_PATH = os.environ.get("OURLISTS_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "ourlists.db"))

# Columns added after the first deploy. (table, column, definition). Additive only.
HISTORY_COLUMNS = [
    ("lists", "keep_history", "INTEGER NOT NULL DEFAULT 0 CHECK (keep_history IN (0,1))"),
    ("list_items", "checked_at", "TEXT"),
    ("list_items", "event", "TEXT"),
]


def ensure_history_columns(path):
    """Add any missing HISTORY_COLUMNS; return the names added. Safe to run every start."""
    con = sqlite3.connect(path)
    added = []
    try:
        for table, col, ddl in HISTORY_COLUMNS:
            have = {r[1] for r in con.execute("PRAGMA table_info(%s)" % table)}
            if col not in have:
                con.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, col, ddl))
                added.append("%s.%s" % (table, col))
        con.commit()
    finally:
        con.close()
    return added


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db


def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def q(sql, *args):
    return get_db().execute(sql, args).fetchall()


def one(sql, *args):
    return get_db().execute(sql, args).fetchone()


def run(sql, *args):
    cur = get_db().execute(sql, args)
    get_db().commit()
    return cur


@contextmanager
def tx():
    """One atomic unit of work.

    `run()` commits per statement, which is right for a single UPDATE and wrong for
    rewriting a recipe: ingredients, steps, collections and the search index have to
    land together or not at all. A half-saved recipe is worse than an unsaved one.
    """
    con = get_db()
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
