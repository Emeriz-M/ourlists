# -*- coding: utf-8 -*-
"""Production entrypoint. waitress, not Flask's dev server.

Fails LOUD and EARLY on a bad database path. sqlite3.connect() creates an empty
file rather than erroring, so a wrong volume mount otherwise produces a container
that starts cleanly and then 500s on every request - the failure mode that looks
like success. Check it here, before serving anything.
"""
import os, sqlite3, sys

import db
from app import app


def ensure_indexes():
    """Bring an already-deployed database up to the current index set.

    IF NOT EXISTS, so it is a no-op on every start after the first. This exists because
    the live database was built by an import that predates idx_recipes_grid, and asking
    for a hand-run SQL command on the NAS is the kind of step that silently never
    happens. Indexes only - this must never touch data.
    """
    con = sqlite3.connect(db.DB_PATH)
    try:
        before = con.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='index' AND name='idx_recipes_grid'"
        ).fetchone()[0]
        con.execute("CREATE INDEX IF NOT EXISTS idx_recipes_grid "
                    "ON recipes(name COLLATE NOCASE, id, photo_file)")
        con.commit()
        if not before:
            print("Our Lists: built idx_recipes_grid (one-off; the library grid now reads "
                  "no table pages)", flush=True)
    except Exception as e:
        # Not fatal. A missing index is slow, not broken, and refusing to start over a
        # performance index would turn a nuisance into an outage.
        print("Our Lists: could not create idx_recipes_grid (%s) - continuing without it, "
              "the library page will just be slower on a cold read" % e,
              file=sys.stderr, flush=True)
    finally:
        con.close()


def ensure_history_columns():
    """Add the print-history columns to a database built before they existed.

    Additive only (ALTER TABLE ... ADD COLUMN), and only when a column is missing, so
    every start after the first is a no-op and no existing row changes. Unlike the
    index above this IS fatal on failure: the list pages read these columns.
    """
    added = db.ensure_history_columns(db.DB_PATH)
    if added:
        print("Our Lists: added column(s) %s (one-off; print history)" % ", ".join(added), flush=True)


def preflight():
    """Return a problem description, or None when the database is usable."""
    path = db.DB_PATH
    if not os.path.exists(path):
        return "database file does not exist: %s" % path
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
        n = con.execute("SELECT COUNT(*) FROM recipes").fetchone()[0]
        lists = con.execute("SELECT COUNT(*) FROM lists").fetchone()[0]
        con.close()
    except Exception as e:
        return "database at %s is not usable (%s)" % (path, e)
    print("Our Lists: database OK - %d recipes, %d lists (%s)" % (n, lists, path), flush=True)
    return None


if __name__ == "__main__":
    problem = preflight()
    if problem:
        print("STARTUP ABORTED: %s" % problem, file=sys.stderr, flush=True)
        print("  This is almost always the /data volume mount pointing somewhere empty, "
              "not a code fault. See DEPLOY.md step 2.", file=sys.stderr, flush=True)
        sys.exit(1)

    ensure_indexes()
    ensure_history_columns()

    from waitress import serve
    port = int(os.environ.get("OURLISTS_PORT", "8713"))
    print("Our Lists listening on 0.0.0.0:%d - NO AUTHENTICATION (see README)" % port, flush=True)
    serve(app, host="0.0.0.0", port=port, threads=8)
