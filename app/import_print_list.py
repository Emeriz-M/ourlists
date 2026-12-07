# -*- coding: utf-8 -*-
"""One-off: import the free-text print list into a history list, "To print".

Usage (inside the container, after the app has started once on the new code so the
history columns exist):

    python /srv/import_print_list.py /data/print_list_import.txt                  # dry run
    python /srv/import_print_list.py /data/print_list_import.txt --apply          # write
    python /srv/import_print_list.py /data/print_list_import.txt --apply --replace

The file's layout (Anthony, 2026-12-07): everything ABOVE the "GENERAL" banner is
history; everything BELOW it is the current queue.  Below GENERAL, a subdivider names
an event ("Nutcracker:" or a "=== NAME ===" banner), and the items after it belong to
that event until the next subdivider.  Items below GENERAL before any subdivider are
general (no event).

Rules, per line, in file order:
  blank                              -> skipped
  only = or * characters (3+)        -> separator, skipped
  the GENERAL banner                 -> the boundary, skipped (required; stops without it)
  above GENERAL, any other line      -> printed (history), its note kept; banners and
                                        "Name:" lines above GENERAL are skipped as headers
  below GENERAL, "Name:" or a banner -> event subdivider, skipped; sets the event
  below GENERAL, any other line      -> open (to print), under the current event
Leading asterisks are stripped.  "name - note" splits at the first " - " into name and
details, unless the part before it is only a number ("3 - Green legs" stays whole).
The dry run prints every line's fate and the totals, which must add up to the line
count.  --apply writes everything in one transaction and refuses if "To print" exists;
--replace first deletes an existing "To print" list, but only when it is still exactly
as an import left it: nothing ticked since, every item from one import, and the
printed and open counts the import recorded in `meta` (when it recorded them).  The
text file is never modified.
"""
import os, re, sqlite3, sys, uuid, datetime

LIST_NAME = "To print"
SEP = re.compile(r"^[=*]{3,}$")


def split_name(body):
    name, details = body, None
    if " - " in body:
        left, right = body.split(" - ", 1)
        if not left.strip().isdigit():
            name, details = left.strip(), right.strip().rstrip("-").strip() or None
    return name.rstrip("-").strip() or body, details


def classify(lines):
    """Return [(lineno, fate, name, details, event)]; fate in blank/sep/boundary/header/printed/open."""
    stripped = [l.strip() for l in lines]
    nonblank = [i for i, s in enumerate(stripped) if s]

    def neighbour(i, step):
        j = nonblank.index(i) + step
        return stripped[nonblank[j]] if 0 <= j < len(nonblank) else ""

    out, below, event = [], False, None
    for i, s in enumerate(stripped):
        n = i + 1
        if not s:
            out.append((n, "blank", None, None, None)); continue
        if SEP.match(s):
            out.append((n, "sep", None, None, None)); continue
        body = s.lstrip("*").strip()
        banner = bool(SEP.match(neighbour(i, -1)) and SEP.match(neighbour(i, 1)))
        if banner and body.upper() == "GENERAL" and not below:
            below = True
            out.append((n, "boundary", body, None, None)); continue
        if banner or body.endswith(":"):
            if below:
                event = body.rstrip(":").strip()
            out.append((n, "header", body, None, None)); continue
        name, details = split_name(body)
        out.append((n, "open" if below else "printed", name, details, event if below else None))
    if not below:
        raise SystemExit("stopped: no GENERAL banner found; the file's layout is not the expected one")
    return out


def main(argv):
    if len(argv) < 2 or argv[1].startswith("-"):
        raise SystemExit(__doc__)
    path, apply, replace = argv[1], "--apply" in argv[2:], "--replace" in argv[2:]
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    rows = classify(lines)
    totals, events = {}, {}
    for n, fate, name, details, event in rows:
        totals[fate] = totals.get(fate, 0) + 1
        if fate in ("printed", "open"):
            print("%4d %-7s %s%s%s" % (n, fate, name, (" | " + details) if details else "",
                                       (" @ " + event) if event else ""))
            if fate == "open":
                events[event or "(general)"] = events.get(event or "(general)", 0) + 1
        elif fate in ("header", "boundary"):
            print("%4d %-7s %s" % (n, fate, name))
    print("\nlines %d: printed %d, open %d, header %d, boundary %d, separator %d, blank %d" % (
        len(lines), totals.get("printed", 0), totals.get("open", 0), totals.get("header", 0),
        totals.get("boundary", 0), totals.get("sep", 0), totals.get("blank", 0)))
    print("open by event: " + ", ".join("%s %d" % kv for kv in events.items()))
    if sum(totals.values()) != len(lines):
        raise SystemExit("stopped: the totals do not add up to the line count")
    if not apply:
        print("Dry run; nothing written.  Add --apply to write.")
        return

    db_path = os.environ.get("OURLISTS_DB", "/data/ourlists.db")
    con = sqlite3.connect(db_path)
    con.execute("PRAGMA foreign_keys=ON")
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(list_items)")}
        lcols = {r[1] for r in con.execute("PRAGMA table_info(lists)")}
        if not {"checked_at", "event"} <= cols or "keep_history" not in lcols:
            raise SystemExit("stopped: history columns missing; start the new app once first")
        old = con.execute("SELECT id FROM lists WHERE name=?", (LIST_NAME,)).fetchall()
        if old and not replace:
            raise SystemExit("stopped: a list named %r already exists; nothing written (see --replace)" % LIST_NAME)
        for (oid,) in old:
            # "still exactly as imported": nothing ticked since (no checked_at), every item
            # from the one import (a single created_at), and, where the import recorded its
            # counts in meta, the same printed and open counts (catches an untick or a
            # delete).  Any doubt stops the run: this deletes a list.
            ticked, stamps = con.execute("""SELECT SUM(checked_at IS NOT NULL), COUNT(DISTINCT created_at)
                                            FROM list_items WHERE list_id=?""", (oid,)).fetchone()
            counts = con.execute("SELECT SUM(checked=1), SUM(checked=0) FROM list_items WHERE list_id=?",
                                 (oid,)).fetchone()
            rec = con.execute("SELECT value FROM meta WHERE key=?", ("print_import:" + oid,)).fetchone()
            problems = []
            if ticked:
                problems.append("%d ticked since" % ticked)
            if stamps and stamps > 1:
                problems.append("items added since")
            if rec and rec[0] != "%d,%d" % (counts[0] or 0, counts[1] or 0):
                problems.append("counts %d printed, %d open differ from the import's %s"
                                % (counts[0] or 0, counts[1] or 0, rec[0]))
            if problems:
                raise SystemExit("stopped: %r has changed since its import (%s); nothing deleted or written"
                                 % (LIST_NAME, "; ".join(problems)))
            print("Replacing %r (%s): %d printed, %d open, unchanged since its import."
                  % (LIST_NAME, oid, counts[0] or 0, counts[1] or 0))
            con.execute("DELETE FROM meta WHERE key=?", ("print_import:" + oid,))
            gone = con.execute("DELETE FROM list_items WHERE list_id=?", (oid,)).rowcount
            con.execute("DELETE FROM lists WHERE id=?", (oid,))
            print("Replaced: deleted the earlier %r list (%s), %d items." % (LIST_NAME, oid, gone))
        now = datetime.datetime.now().isoformat(timespec="seconds")
        lid = uuid.uuid4().hex
        pos = con.execute("SELECT COALESCE(MAX(position),0)+1 FROM lists").fetchone()[0]
        con.execute("INSERT INTO lists(id,name,position,is_archived,keep_history) VALUES(?,?,?,0,1)",
                    (lid, LIST_NAME, pos))
        k = 0
        for n, fate, name, details, event in rows:
            if fate not in ("printed", "open"):
                continue
            k += 1
            con.execute("""INSERT INTO list_items(list_id,name,details,event,checked,position,created_at,checked_at)
                           VALUES(?,?,?,?,?,?,?,NULL)""",
                        (lid, name, details, event, 1 if fate == "printed" else 0, k, now))
        got = con.execute("SELECT SUM(checked=1), SUM(checked=0) FROM list_items WHERE list_id=?", (lid,)).fetchone()
        con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                    ("print_import:" + lid, "%d,%d" % (got[0] or 0, got[1] or 0)))
        con.commit()
        print("Written: list %r (%s): %d printed, %d open." % (LIST_NAME, lid, got[0] or 0, got[1] or 0))
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()


if __name__ == "__main__":
    main(sys.argv)
