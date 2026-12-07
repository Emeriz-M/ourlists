# -*- coding: utf-8 -*-
"""One-off: import the free-text print list into a new history list, "To print".

Usage (inside the container, after the app has started once on the new code so the
history columns exist):

    python /srv/import_print_list.py /data/print_list_import.txt            # dry run
    python /srv/import_print_list.py /data/print_list_import.txt --apply    # write

Rules, applied per line, in file order:
  blank                          -> skipped
  only = or * characters (3+)    -> separator, skipped; ends the current section
  sits between two separators    -> event banner ("FOR X"), skipped, tags nothing
  ends with ":"                  -> section header, skipped; "[Name]" is prefixed to the
                                    details of each item until a separator or a gap of
                                    two or more blank lines
  contains the word DONE         -> a printed item (ticked, no date: printed before
    (upper case)                    dates were kept)
  anything else                  -> an open item (still to print)
Leading asterisks are stripped.  "name - note" splits at the first " - " into name and
details, unless the part before it is only a number ("3 - Green legs" stays whole).
The dry run prints every line's fate and the totals, which must add up to the line
count.  --apply refuses if a list named "To print" already exists, and writes
everything in one transaction.  The text file is never modified.
"""
import os, re, sqlite3, sys, uuid, datetime

LIST_NAME = "To print"
SEP = re.compile(r"^[=*]{3,}$")
DONE = re.compile(r"\bDONE\b")


def classify(lines):
    """Return [(lineno, fate, name, details)] with fate in blank/sep/header/printed/open."""
    stripped = [l.strip() for l in lines]
    nonblank = [i for i, s in enumerate(stripped) if s]

    def neighbour(i, step):
        j = nonblank.index(i) + step
        return stripped[nonblank[j]] if 0 <= j < len(nonblank) else ""

    # Only "Name:" headers tag their items: they end at a separator or a gap of two or
    # more blank lines, which the file uses consistently.  "=== FOR X ===" banners are
    # skipped without tagging: where such an event's items end is not marked in the
    # file, and a wrong tag on hundreds of items is worse than none.
    out, section, blanks = [], None, 0
    for i, s in enumerate(stripped):
        n = i + 1
        if not s:
            blanks += 1
            if blanks >= 2:
                section = None
            out.append((n, "blank", None, None)); continue
        blanks = 0
        if SEP.match(s):
            section = None
            out.append((n, "sep", None, None)); continue
        body = s.lstrip("*").strip()
        banner = SEP.match(neighbour(i, -1)) and SEP.match(neighbour(i, 1))
        if body.endswith(":") or banner:
            section = body.rstrip(":").strip() if body.endswith(":") else None
            out.append((n, "header", body, None)); continue
        name, details = body, None
        if " - " in body:
            left, right = body.split(" - ", 1)
            if not left.strip().isdigit():
                name, details = left.strip(), right.strip().rstrip("-").strip() or None
        name = name.rstrip("-").strip() or body
        if section:
            details = "[%s] %s" % (section, details) if details else "[%s]" % section
        out.append((n, "printed" if DONE.search(body) else "open", name, details))
    return out


def main(argv):
    if len(argv) < 2 or argv[1].startswith("-"):
        raise SystemExit(__doc__)
    path, apply = argv[1], "--apply" in argv[2:]
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    rows = classify(lines)
    totals = {}
    for n, fate, name, details in rows:
        totals[fate] = totals.get(fate, 0) + 1
        if fate in ("printed", "open"):
            print("%4d %-7s %s%s" % (n, fate, name, (" | " + details) if details else ""))
        elif fate == "header":
            print("%4d header  %s" % (n, name))
    print("\nlines %d: printed %d, open %d, header %d, separator %d, blank %d" % (
        len(lines), totals.get("printed", 0), totals.get("open", 0), totals.get("header", 0),
        totals.get("sep", 0), totals.get("blank", 0)))
    if sum(totals.values()) != len(lines):
        raise SystemExit("stopped: the totals do not add up to the line count")
    if not apply:
        print("Dry run; nothing written.  Add --apply to write.")
        return

    db_path = os.environ.get("OURLISTS_DB", "/data/ourlists.db")
    con = sqlite3.connect(db_path)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(list_items)")}
        lcols = {r[1] for r in con.execute("PRAGMA table_info(lists)")}
        if "checked_at" not in cols or "keep_history" not in lcols:
            raise SystemExit("stopped: history columns missing; start the new app once first")
        if con.execute("SELECT 1 FROM lists WHERE name=?", (LIST_NAME,)).fetchone():
            raise SystemExit("stopped: a list named %r already exists; nothing written" % LIST_NAME)
        now = datetime.datetime.now().isoformat(timespec="seconds")
        lid = uuid.uuid4().hex
        pos = con.execute("SELECT COALESCE(MAX(position),0)+1 FROM lists").fetchone()[0]
        con.execute("INSERT INTO lists(id,name,position,is_archived,keep_history) VALUES(?,?,?,0,1)",
                    (lid, LIST_NAME, pos))
        k = 0
        for n, fate, name, details in rows:
            if fate not in ("printed", "open"):
                continue
            k += 1
            con.execute("""INSERT INTO list_items(list_id,name,details,checked,position,created_at,checked_at)
                           VALUES(?,?,?,?,?,?,NULL)""", (lid, name, details, 1 if fate == "printed" else 0, k, now))
        con.commit()
        got = con.execute("SELECT SUM(checked=1), SUM(checked=0) FROM list_items WHERE list_id=?", (lid,)).fetchone()
        print("Written: list %r (%s): %d printed, %d open." % (LIST_NAME, lid, got[0] or 0, got[1] or 0))
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()


if __name__ == "__main__":
    main(sys.argv)
