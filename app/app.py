# -*- coding: utf-8 -*-
"""Our Lists - self-hosted lists, recipes and meal planning.

NO AUTHENTICATION. Binds to all interfaces. Correct on a LAN behind WireGuard,
a genuine hazard if port-forwarded. See README before exposing it.
"""
import os, uuid, datetime, math
from flask import (Flask, render_template, request, redirect, url_for, flash,
                   send_from_directory, abort)
import db
from db import q, one, run
import recipe_import

HERE = os.path.dirname(os.path.abspath(__file__))
PHOTO_DIR = os.environ.get("OURLISTS_PHOTOS", os.path.abspath(os.path.join(HERE, "..", "export", "photos")))
PER_PAGE = 40

app = Flask(__name__)
app.secret_key = os.environ.get("OURLISTS_SECRET") or os.urandom(24)
app.teardown_appcontext(db.close_db)


def newid():
    return uuid.uuid4().hex


def now():
    return datetime.datetime.now().isoformat(timespec="seconds")


@app.template_filter("mins")
def mins(seconds):
    """Durations are stored as seconds (the source's own unit). Show minutes/hours."""
    if not seconds:
        return ""
    m = int(seconds) // 60
    if m < 60:
        return "%d min" % m
    h, r = divmod(m, 60)
    return ("%dh %dm" % (h, r)) if r else ("%dh" % h)


@app.context_processor
def nav():
    return {"all_lists": q("SELECT id,name FROM lists WHERE is_archived=0 ORDER BY position")}


# ------------------------------------------------------- writing recipes ---
# ONE path writes a recipe: URL import, manual create and edit all come through
# write_recipe(). They differed only by accident before, and that is exactly how a
# search index drifts away from the tables it is supposed to describe.

# Photo uploads. The extension decides the type and the file is renamed to the
# recipe id, so nothing the browser sends is ever used as a path.
PHOTO_EXTS = {".jpg": ".jpg", ".jpeg": ".jpg", ".png": ".png", ".webp": ".webp", ".gif": ".gif"}
app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024   # a recipe photo, not a video


def nl(text):
    """Browsers post CRLF. Normalise before any split, or a blank-line split never
    matches, because the blank line is really a carriage return pair."""
    return (text or "").replace("\r\n", "\n").replace("\r", "\n")


def split_ingredients(text):
    return [l.strip() for l in nl(text).splitlines() if l.strip()]


def split_steps(text):
    """A blank line separates steps, so one step may run to several lines. With no
    blank line anywhere, fall back to one step per line - that is how the import
    form arrives and it has to keep working."""
    parts = [s.strip() for s in nl(text).split("\n\n") if s.strip()]
    if len(parts) <= 1:
        parts = [l.strip() for l in nl(text).splitlines() if l.strip()]
    return parts


def minutes_to_seconds(v):
    """Storage is seconds, the source's own unit (schema.sql). Forms take minutes."""
    try:
        return int(v) * 60 if str(v or "").strip() else None
    except (TypeError, ValueError):
        return None


def fts_row(con, rid):
    """The exact text indexed for one recipe, rebuilt from the tables it came from.

    recipes_fts is CONTENTLESS (content = '' in schema.sql): SQLite keeps no copy of
    the text, so deleting a row means handing the ORIGINAL column values back. If
    they do not match what was indexed, the old terms stay in the index and a search
    keeps returning a recipe that no longer contains the word. Assembled here exactly
    as import_anylist.py assembles it - if one changes, the other changes with it.
    """
    r = con.execute("SELECT rowid, name, source_name, note FROM recipes WHERE id=?", (rid,)).fetchone()
    if r is None:
        return None
    ings = " ".join(x[0] for x in con.execute(
        "SELECT raw FROM ingredients WHERE recipe_id=? ORDER BY position", (rid,)))
    steps = " ".join(x[0] for x in con.execute(
        "SELECT text FROM steps WHERE recipe_id=? ORDER BY position", (rid,)))
    return (r["rowid"], r["name"], ings, steps, r["source_name"] or "", r["note"] or "")


def fts_unindex(con, rid):
    """Must run BEFORE the tables change - the old values are the delete key."""
    row = fts_row(con, rid)
    if row:
        con.execute("INSERT INTO recipes_fts(recipes_fts,rowid,name,ingredients,steps,"
                    "source_name,note) VALUES('delete',?,?,?,?,?,?)", row)


def fts_index(con, rid):
    row = fts_row(con, rid)
    if row:
        con.execute("INSERT INTO recipes_fts(rowid,name,ingredients,steps,source_name,note)"
                    " VALUES(?,?,?,?,?,?)", row)


def save_photo(rid, fs):
    """Write an uploaded photo as the recipe id plus extension into PHOTO_DIR, and
    return the path stored in the row.

    The photos volume is expected to be mounted writable, but the app must not
    ASSUME that: a container recreated with :ro back on the volume would fail
    here, and it must fail LOUDLY. A swallowed error looks exactly like "the upload
    worked and then the picture vanished", which is the worst thing this could do.
    """
    if not fs or not fs.filename:
        return None
    ext = PHOTO_EXTS.get(os.path.splitext(fs.filename)[1].lower())
    if not ext:
        raise ValueError("Unsupported image type - use JPG, PNG, WEBP or GIF.")
    try:
        if not os.path.isdir(PHOTO_DIR):
            os.makedirs(PHOTO_DIR)
        fs.save(os.path.join(PHOTO_DIR, rid + ext))
    except OSError as e:
        raise ValueError("Could not save the photo to %s (%s). That directory is mounted "
                         "read-only in the container - drop ':ro' from the photos volume "
                         "in the shared compose file to allow uploads."
                         % (PHOTO_DIR, e.strerror or e))
    # Same shape as the imported rows, 'photos/<id>.jpg'. The views take the basename.
    return "photos/" + rid + ext


def save_photo_from_url(rid, url):
    """Download an image and store it as this recipe's photo. Returns the stored path.

    Separate from save_photo() because the failure modes are different: an upload can
    only fail on the disk, while this can fail on the network, on the content, or on
    the size. Both end up writing the same <recipe id><ext> filename, so a recipe can
    never accumulate photos.
    """
    data, ext = recipe_import.fetch_image(url)      # raises ValueError, with a reason
    try:
        if not os.path.isdir(PHOTO_DIR):
            os.makedirs(PHOTO_DIR)
        with open(os.path.join(PHOTO_DIR, rid + ext), "wb") as fh:
            fh.write(data)
    except OSError as e:
        raise ValueError("Downloaded the image but could not save it to %s (%s)."
                         % (PHOTO_DIR, e.strerror or e))
    return "photos/" + rid + ext


def write_recipe(rid, f, photo=None, create=False, source_id=None):
    """Create or replace one recipe atomically. Returns (n_ingredients, n_steps).

    Ingredients and steps are deleted and rewritten rather than patched in place:
    they carry UNIQUE(recipe_id, position), so patching collides the instant a line
    is inserted or removed halfway up the list. Rows, collections and the search
    index all land in one transaction, because a half-saved recipe is worse than an
    unsaved one.
    """
    name = (f.get("name") or "").strip()
    if not name:
        raise ValueError("A recipe needs a name.")
    ings = split_ingredients(f.get("ingredients"))
    steps = split_steps(f.get("steps"))
    try:
        rating = max(0, min(5, int(f.get("rating") or 0)))
    except ValueError:
        rating = 0
    # File I/O first, and outside the transaction: a written file cannot be rolled
    # back, so fail on the disk before touching the database rather than after.
    photo_file = save_photo(rid, photo)
    photo_note = ""
    if not photo_file and (f.get("image_url") or "").strip():
        # An uploaded file wins: it is the more deliberate act of the two.
        # A failed download must NOT lose the edit - report it and save the rest.
        try:
            photo_file = save_photo_from_url(rid, f.get("image_url"))
        except ValueError as e:
            photo_note = " Photo not saved: %s" % e

    with db.tx() as con:
        if create:
            con.execute("INSERT INTO recipes(id,name,rating,created_at,updated_at,source_id)"
                        " VALUES(?,?,0,?,?,?)", (rid, name, now(), now(), source_id or "manual"))
        else:
            fts_unindex(con, rid)
        con.execute("""UPDATE recipes SET name=?, note=?, source_name=?, source_url=?, rating=?,
                       prep_seconds=?, cook_seconds=?, servings=?, updated_at=? WHERE id=?""",
                    (name, (f.get("note") or "").strip() or None,
                     (f.get("source_name") or "").strip() or None,
                     (f.get("source_url") or "").strip() or None, rating,
                     minutes_to_seconds(f.get("prep_min")), minutes_to_seconds(f.get("cook_min")),
                     (f.get("servings") or "").strip() or None, now(), rid))
        if photo_file:
            con.execute("UPDATE recipes SET photo_file=? WHERE id=?", (photo_file, rid))
        elif f.get("remove_photo"):
            # Clears the link only. The file stays on disk: that directory is the
            # household's archive of 2,061 images and a mis-tap must not eat one.
            con.execute("UPDATE recipes SET photo_file=NULL WHERE id=?", (rid,))

        con.execute("DELETE FROM ingredients WHERE recipe_id=?", (rid,))
        for i, line in enumerate(ings):
            con.execute("INSERT INTO ingredients(recipe_id,position,raw) VALUES(?,?,?)", (rid, i, line))
        con.execute("DELETE FROM steps WHERE recipe_id=?", (rid,))
        for i, s in enumerate(steps):
            con.execute("INSERT INTO steps(recipe_id,position,text) VALUES(?,?,?)", (rid, i, s))

        con.execute("DELETE FROM recipe_collections WHERE recipe_id=?", (rid,))
        picked = list(f.getlist("coll")) if hasattr(f, "getlist") else []
        fresh = (f.get("new_collection") or "").strip()
        if fresh:
            row = con.execute("SELECT id FROM collections WHERE name=? COLLATE NOCASE", (fresh,)).fetchone()
            if row:
                picked.append(row["id"])
            else:
                cid = newid()
                con.execute("INSERT INTO collections(id,name,position) VALUES(?,?,0)", (cid, fresh))
                picked.append(cid)
        for i, cid in enumerate(dict.fromkeys(picked)):   # dedupe, keep the order shown
            con.execute("INSERT INTO recipe_collections(recipe_id,collection_id,position)"
                        " VALUES(?,?,?)", (rid, cid, i))

        fts_index(con, rid)
    return len(ings), len(steps), photo_note


def blank_values():
    return {"name": "", "note": "", "source_name": "", "source_url": "", "rating": 0,
            "prep_min": "", "cook_min": "", "servings": "", "ingredients": "", "steps": "",
            "photo_file": None}


def values_from_recipe(r, ings, steps):
    """Steps are joined with a BLANK LINE, matching split_steps(), so a step that runs
    to several lines survives the round trip instead of splitting into several steps."""
    return {"name": r["name"], "note": r["note"] or "", "source_name": r["source_name"] or "",
            "source_url": r["source_url"] or "", "rating": r["rating"] or 0,
            "prep_min": (r["prep_seconds"] // 60) if r["prep_seconds"] else "",
            "cook_min": (r["cook_seconds"] // 60) if r["cook_seconds"] else "",
            "servings": r["servings"] or "", "photo_file": r["photo_file"],
            "ingredients": "\n".join(i["raw"] for i in ings),
            "steps": "\n\n".join(s["text"] for s in steps)}


def values_from_form(f, photo_file=None):
    """Re-render after a validation failure with what was actually typed. Losing a
    long ingredient list to a missing name is not an acceptable way to say no."""
    v = blank_values()          # every key the template reads must exist, even the
    v.update(f.to_dict())       # ones a checkbox or select left out of the post
    v["photo_file"] = photo_file
    return v


def all_collections():
    return q("SELECT id,name FROM collections ORDER BY name COLLATE NOCASE")


# ------------------------------------------------------------------ lists ---
@app.route("/")
def index():
    return redirect(url_for("lists_view"))


@app.route("/lists")
def lists_view():
    rows = q("""SELECT l.id, l.name,
                       SUM(CASE WHEN li.checked=0 THEN 1 ELSE 0 END) AS remaining,
                       COUNT(li.id) AS total
                FROM lists l LEFT JOIN list_items li ON li.list_id=l.id
                WHERE l.is_archived=0 GROUP BY l.id ORDER BY l.position""")
    return render_template("lists.html", lists=rows)


@app.route("/list/<lid>")
def list_view(lid):
    lst = one("SELECT * FROM lists WHERE id=?", lid)
    if not lst:
        abort(404)
    # store-walk order: category position decides the order you walk the shop
    rows = q("""SELECT li.*, COALESCE(c.name,'Uncategorised') AS cat_name,
                       COALESCE(c.position, 999) AS cat_pos
                FROM list_items li LEFT JOIN categories c ON c.slug=li.category_slug
                WHERE li.list_id=? ORDER BY li.checked, cat_pos, li.position, li.id""", lid)
    groups, done = [], []
    for r in rows:
        if r["checked"]:
            done.append(r)
        else:
            if not groups or groups[-1][0] != r["cat_name"]:
                groups.append((r["cat_name"], []))
            groups[-1][1].append(r)
    done_total = len(done)
    events = []
    if lst["keep_history"]:
        # open items grouped by event: General (no event) first, then each event in the
        # order its first item was added; within a group, list order
        open_items = [r for g in groups for r in g[1]]
        open_items.sort(key=lambda r: (r["position"], r["id"]))
        groups = []
        for r in sorted(open_items, key=lambda r: r["event"] is not None):
            label = r["event"] or "General"
            g = next((g for g in groups if g[0] == label), None)
            if g is None:
                g = (label, []); groups.append(g)
            g[1].append(r)
        events = [r["event"] for r in q("""SELECT event, MIN(position) p FROM list_items
                                           WHERE list_id=? AND event IS NOT NULL
                                           GROUP BY event ORDER BY p""", lid)]
        # newest print first; items ticked before dates were kept sort last, in list order
        # (sorted() is stable under reverse=True, so equal keys keep their order)
        done = sorted(done, key=lambda r: r["checked_at"] or "", reverse=True)[:HISTORY_RECENT]
    cats = q("SELECT slug,name FROM categories ORDER BY position")
    return render_template("list.html", lst=lst, groups=groups, done=done, cats=cats,
                           done_total=done_total, events=events)


HISTORY_RECENT = 10   # printed items shown on a history list's own page; the rest on History


@app.route("/list/<lid>/history")
def list_history(lid):
    """Every ticked item on a history list, newest first, grouped by month, filterable."""
    lst = one("SELECT * FROM lists WHERE id=?", lid)
    if not lst or not lst["keep_history"]:
        abort(404)
    term = (request.args.get("q") or "").strip()
    sql = "SELECT * FROM list_items WHERE list_id=? AND checked=1"
    args = [lid]
    if term:
        sql += " AND (name LIKE ? OR COALESCE(details,'') LIKE ? OR COALESCE(event,'') LIKE ?)"
        args += ["%" + term + "%"] * 3
    rows = q(sql + " ORDER BY checked_at IS NULL, checked_at DESC, position", *args)
    months = []
    for r in rows:
        label = r["checked_at"][:7] if r["checked_at"] else "Before dates were kept"
        if not months or months[-1][0] != label:
            months.append((label, []))
        months[-1][1].append(r)
    return render_template("history.html", lst=lst, months=months, term=term, n=len(rows))


@app.route("/list/<lid>/add", methods=["POST"])
def item_add(lid):
    name = (request.form.get("name") or "").strip()
    if name:
        run("""INSERT INTO list_items(list_id,name,details,category_slug,checked,position,created_at,event)
               VALUES(?,?,?,?,0,(SELECT COALESCE(MAX(position),0)+1 FROM list_items WHERE list_id=?),?,?)""",
            lid, name, (request.form.get("details") or "").strip() or None,
            request.form.get("category") or None, lid, now(),
            (request.form.get("event") or "").strip() or None)
    return redirect(url_for("list_view", lid=lid))


@app.route("/item/<int:iid>/toggle", methods=["POST"])
def item_toggle(iid):
    row = one("SELECT list_id, checked FROM list_items WHERE id=?", iid)
    if not row:
        abort(404)
    if row["checked"]:
        run("UPDATE list_items SET checked=0, checked_at=NULL WHERE id=?", iid)
    else:
        run("UPDATE list_items SET checked=1, checked_at=? WHERE id=?", now(), iid)
    back = request.form.get("back")
    if back == "history":
        return redirect(url_for("list_history", lid=row["list_id"]))
    return redirect(url_for("list_view", lid=row["list_id"]))


def _item_and_list(iid):
    it = one("SELECT * FROM list_items WHERE id=?", iid)
    if not it:
        abort(404)
    return it, one("SELECT * FROM lists WHERE id=?", it["list_id"])


def _group_siblings(it, lst):
    """The items shown in the same group as `it`, in display order.

    A history list groups open items by event; a shopping list by category. Ticked
    items are not reordered (a history list orders them by date), so only open items
    have siblings."""
    key = "event" if lst["keep_history"] else "category_slug"
    return q("""SELECT id, position FROM list_items WHERE list_id=? AND checked=0
                AND %s IS ? ORDER BY position, id""" % key, it["list_id"], it[key])


@app.route("/item/<int:iid>/edit", methods=["GET", "POST"])
def item_edit(iid):
    """Change an item's name, notes and event (history list) or category (shopping list).

    Never touches checked or checked_at: editing a printed item keeps its print date."""
    it, lst = _item_and_list(iid)
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        if not name:
            flash("An item needs a name; nothing was changed.")
            return redirect(url_for("item_edit", iid=iid))
        details = (request.form.get("details") or "").strip() or None
        if lst["keep_history"]:
            group_col, new = "event", (request.form.get("event") or "").strip() or None
        else:
            group_col, new = "category_slug", request.form.get("category") or None
        with db.tx() as con:
            con.execute("UPDATE list_items SET name=?, details=? WHERE id=?", (name, details, iid))
            if new != it[group_col]:
                # a new group: the item lands at the bottom of it
                pos = con.execute("SELECT COALESCE(MAX(position),0)+1 FROM list_items WHERE list_id=?",
                                  (it["list_id"],)).fetchone()[0]
                con.execute("UPDATE list_items SET %s=?, position=? WHERE id=?" % group_col, (new, pos, iid))
        flash("Saved.")
        return redirect(url_for("list_view", lid=it["list_id"]))
    sibs = [] if it["checked"] else _group_siblings(it, lst)
    idx = next((k for k, s in enumerate(sibs) if s["id"] == iid), None)
    events = [r["event"] for r in q("""SELECT event, MIN(position) p FROM list_items WHERE list_id=?
                                       AND event IS NOT NULL GROUP BY event ORDER BY p""", it["list_id"])]
    cats = q("SELECT slug,name FROM categories ORDER BY position")
    return render_template("edit_item.html", it=it, lst=lst, events=events, cats=cats,
                           idx=idx, count=len(sibs))


@app.route("/item/<int:iid>/move", methods=["POST"])
def item_move(iid):
    """Move an open item to the top, up one, down one, or to the bottom of its group.

    The group's own position numbers are reshuffled among themselves, so no other
    group, and no ticked item, changes order."""
    it, lst = _item_and_list(iid)
    if it["checked"]:
        abort(400)
    sibs = _group_siblings(it, lst)
    ids = [s["id"] for s in sibs]
    slots = sorted(s["position"] for s in sibs)
    k = ids.index(iid)
    to = {"top": 0, "up": max(k - 1, 0), "down": min(k + 1, len(ids) - 1),
          "bottom": len(ids) - 1}.get(request.form.get("to"))
    if to is None:
        abort(400)
    ids.insert(to, ids.pop(k))
    if len(set(slots)) != len(slots):
        # duplicate positions (possible in old data) cannot hold an order: renumber the group
        base = slots[0]
        slots = list(range(base, base + len(slots)))
    with db.tx() as con:
        for item_id, pos in zip(ids, slots):
            con.execute("UPDATE list_items SET position=? WHERE id=?", (pos, item_id))
    return redirect(url_for("item_edit", iid=iid))


@app.route("/item/<int:iid>/delete", methods=["POST"])
def item_delete(iid):
    row = one("""SELECT li.list_id, li.checked, l.keep_history FROM list_items li
                 JOIN lists l ON l.id=li.list_id WHERE li.id=?""", iid)
    if not row:
        abort(404)
    if row["keep_history"] and row["checked"]:
        # history is the point of this list: a printed item is never deleted
        flash("Printed items are kept as history. Untick it first if it was a mistake.")
        return redirect(url_for("list_view", lid=row["list_id"]))
    run("DELETE FROM list_items WHERE id=?", iid)
    return redirect(url_for("list_view", lid=row["list_id"]))


@app.route("/list/<lid>/clear-checked", methods=["POST"])
def list_clear(lid):
    lst = one("SELECT keep_history FROM lists WHERE id=?", lid)
    if not lst:
        abort(404)
    if lst["keep_history"]:
        flash("This list keeps its history; nothing was cleared.")
        return redirect(url_for("list_view", lid=lid))
    n = run("DELETE FROM list_items WHERE list_id=? AND checked=1", lid).rowcount
    flash("Cleared %d checked item%s." % (n, "" if n == 1 else "s"))
    return redirect(url_for("list_view", lid=lid))


# ---------------------------------------------------------------- recipes ---
@app.route("/recipes")
def recipes_view():
    term = (request.args.get("q") or "").strip()
    coll = request.args.get("c") or ""
    page = max(1, int(request.args.get("p") or 1))
    args, where, join = [], [], ""
    if term:
        # FTS5: quote the term so punctuation can't be read as query syntax
        join = "JOIN recipes_fts f ON f.rowid = r.rowid"
        where.append("recipes_fts MATCH ?")
        args.append('"%s"' % term.replace('"', ' '))
    if coll:
        join += " JOIN recipe_collections rc ON rc.recipe_id=r.id"
        where.append("rc.collection_id=?")
        args.append(coll)
    w = ("WHERE " + " AND ".join(where)) if where else ""
    total = one("SELECT COUNT(*) n FROM recipes r %s %s" % (join, w), *args)["n"]
    # THREE COLUMNS, NOT r.* - and that is what makes idx_recipes_grid a COVERING
    # index, so the unfiltered grid never touches a table page. recipes.html reads
    # exactly id, name and photo_file; adding a fourth column here silently costs
    # the covering plan back. Verified with EXPLAIN QUERY PLAN, which must say
    # "SCAN r USING COVERING INDEX idx_recipes_grid".
    rows = q("SELECT r.id, r.name, r.photo_file FROM recipes r %s %s "
             "ORDER BY r.name COLLATE NOCASE LIMIT ? OFFSET ?"
             % (join, w), *(args + [PER_PAGE, (page - 1) * PER_PAGE]))
    colls = q("""SELECT c.id,c.name,COUNT(rc.recipe_id) n FROM collections c
                 LEFT JOIN recipe_collections rc ON rc.collection_id=c.id
                 GROUP BY c.id ORDER BY c.name COLLATE NOCASE""")
    return render_template("recipes.html", recipes=rows, total=total, page=page,
                           pages=max(1, math.ceil(total / PER_PAGE)), term=term,
                           colls=colls, coll=coll)


@app.route("/recipe/<rid>")
def recipe_view(rid):
    r = one("SELECT * FROM recipes WHERE id=?", rid)
    if not r:
        abort(404)
    return render_template(
        "recipe.html", r=r,
        ingredients=q("SELECT * FROM ingredients WHERE recipe_id=? ORDER BY position", rid),
        steps=q("SELECT * FROM steps WHERE recipe_id=? ORDER BY position", rid),
        colls=q("""SELECT c.id,c.name FROM collections c JOIN recipe_collections rc
                   ON rc.collection_id=c.id WHERE rc.recipe_id=? ORDER BY c.name""", rid),
        planned=q("SELECT date,label FROM meal_events WHERE recipe_id=? ORDER BY date DESC LIMIT 5", rid))


@app.route("/recipe/<rid>/to-list", methods=["POST"])
def recipe_to_list(rid):
    lid = request.form.get("list_id")
    picked = request.form.getlist("ing")
    if not lid or not picked:
        flash("Nothing added - pick a list and at least one ingredient.")
        return redirect(url_for("recipe_view", rid=rid))
    base = one("SELECT COALESCE(MAX(position),0) p FROM list_items WHERE list_id=?", lid)["p"]
    for i, ing_id in enumerate(picked, 1):
        ing = one("SELECT raw FROM ingredients WHERE id=? AND recipe_id=?", ing_id, rid)
        if ing:
            run("""INSERT INTO list_items(list_id,name,category_slug,checked,position,
                   from_recipe_id,created_at) VALUES(?,?,NULL,0,?,?,?)""",
                lid, ing["raw"], base + i, rid, now())
    flash("Added %d ingredient%s." % (len(picked), "" if len(picked) == 1 else "s"))
    return redirect(url_for("list_view", lid=lid))


@app.route("/recipe/new", methods=["GET", "POST"])
def recipe_new():
    if request.method == "POST":
        rid = newid()
        try:
            n_ing, n_step, pnote = write_recipe(rid, request.form, request.files.get("photo"),
                                                create=True, source_id="manual")
        except ValueError as e:
            flash(str(e))
            return render_template("recipe_form.html", mode="new", rid=None,
                                   v=values_from_form(request.form),
                                   colls=all_collections(), selected=request.form.getlist("coll"))
        flash("Saved '%s' - %d ingredients, %d steps.%s"
              % (request.form.get("name", "").strip(), n_ing, n_step, pnote))
        return redirect(url_for("recipe_view", rid=rid))
    return render_template("recipe_form.html", mode="new", rid=None, v=blank_values(),
                           colls=all_collections(), selected=[])


@app.route("/recipe/<rid>/edit", methods=["GET", "POST"])
def recipe_edit(rid):
    r = one("SELECT * FROM recipes WHERE id=?", rid)
    if not r:
        abort(404)
    if request.method == "POST":
        try:
            n_ing, n_step, pnote = write_recipe(rid, request.form, request.files.get("photo"))
        except ValueError as e:
            flash(str(e))
            return render_template("recipe_form.html", mode="edit", rid=rid,
                                   v=values_from_form(request.form, r["photo_file"]),
                                   colls=all_collections(), selected=request.form.getlist("coll"))
        flash("Saved - %d ingredients, %d steps.%s" % (n_ing, n_step, pnote))
        return redirect(url_for("recipe_view", rid=rid))
    v = values_from_recipe(
        r,
        q("SELECT raw FROM ingredients WHERE recipe_id=? ORDER BY position", rid),
        q("SELECT text FROM steps WHERE recipe_id=? ORDER BY position", rid))
    selected = [c["collection_id"] for c in
                q("SELECT collection_id FROM recipe_collections WHERE recipe_id=?", rid)]
    return render_template("recipe_form.html", mode="edit", rid=rid, v=v,
                           colls=all_collections(), selected=selected)


@app.route("/recipe/<rid>/delete", methods=["POST"])
def recipe_delete(rid):
    r = one("SELECT name FROM recipes WHERE id=?", rid)
    if not r:
        abort(404)
    with db.tx() as con:
        fts_unindex(con, rid)      # before the row goes; its values are the delete key
        con.execute("DELETE FROM recipes WHERE id=?", (rid,))
    # Ingredients, steps and collection membership go with it by ON DELETE CASCADE.
    # Meal-plan entries survive with their snapshot title, which is the whole reason
    # meal_events.title is denormalised (schema.sql). The photo file is left on disk.
    flash("Deleted '%s'. Meal-plan entries keep the name; the photo file was left alone."
          % r["name"])
    return redirect(url_for("recipes_view"))


@app.route("/photo/<path:fn>")
def photo(fn):
    return send_from_directory(PHOTO_DIR, fn)


# -------------------------------------------------------------- meal plan ---
def week_start(d=None):
    d = d or datetime.date.today()
    return d - datetime.timedelta(days=d.weekday())   # Monday


@app.route("/plan")
def plan_view():
    try:
        start = datetime.date.fromisoformat(request.args["w"]) if request.args.get("w") else week_start()
    except ValueError:
        start = week_start()
    start = week_start(start)
    end = start + datetime.timedelta(days=6)
    rows = q("""SELECT e.*, r.photo_file FROM meal_events e
                LEFT JOIN recipes r ON r.id=e.recipe_id
                WHERE e.date BETWEEN ? AND ? ORDER BY e.date, e.position, e.id""",
             str(start), str(end))
    days = []
    for i in range(7):
        d = start + datetime.timedelta(days=i)
        days.append({"date": d, "iso": str(d),
                     "events": [r for r in rows if r["date"] == str(d)]})
    return render_template("plan.html", days=days, start=start, end=end,
                           prev=str(start - datetime.timedelta(days=7)),
                           next=str(start + datetime.timedelta(days=7)),
                           today=str(datetime.date.today()),
                           labels=q("SELECT name FROM meal_labels ORDER BY position"))


@app.route("/plan/add", methods=["POST"])
def plan_add():
    date = request.form.get("date")
    rid = request.form.get("recipe_id") or None
    title = (request.form.get("title") or "").strip()
    if rid:
        rec = one("SELECT name FROM recipes WHERE id=?", rid)
        title = title or (rec["name"] if rec else "")
    if not date or not title:
        flash("Need a date and either a recipe or a title.")
    else:
        run("""INSERT INTO meal_events(id,date,recipe_id,title,label,scale,position)
               VALUES(?,?,?,?,?,1.0,(SELECT COALESCE(MAX(position),0)+1 FROM meal_events WHERE date=?))""",
            newid(), date, rid, title, request.form.get("label") or None, date)
    return redirect(url_for("plan_view", w=request.form.get("week") or date))


@app.route("/plan/<eid>/delete", methods=["POST"])
def plan_delete(eid):
    row = one("SELECT date FROM meal_events WHERE id=?", eid)
    run("DELETE FROM meal_events WHERE id=?", eid)
    return redirect(url_for("plan_view", w=request.form.get("week") or (row["date"] if row else None)))


# ----------------------------------------------------------- import by URL ---
@app.route("/import", methods=["GET", "POST"])
def import_view():
    parsed, note, url = None, "", ""
    if request.method == "POST" and request.form.get("action") == "fetch":
        url = (request.form.get("url") or "").strip()
        if url:
            parsed, note = recipe_import.from_url(url)
            if parsed is None:
                flash(note or "Could not read that page.")
    return render_template("import.html", parsed=parsed, note=note, url=url,
                           lists=q("SELECT id,name FROM lists ORDER BY position"))


@app.route("/import/save", methods=["POST"])
def import_save():
    rid = newid()
    # The review form carries the address it FOUND plus a checkbox. Copy the form and
    # promote one to the other only when ticked, so an unticked box means the download
    # code is never reached - not that it runs and is thrown away.
    form = request.form.copy()
    if form.get("want_image") and form.get("found_image_url"):
        form["image_url"] = form["found_image_url"]
    else:
        form.pop("image_url", None)
    rid_form = form
    try:
        n_ing, n_step, pnote = write_recipe(rid, rid_form, request.files.get("photo"),
                                            create=True, source_id="url-import")
    except ValueError as e:
        flash(str(e))
        return redirect(url_for("import_view"))
    flash("Saved '%s' - %d ingredients, %d steps.%s"
          % (form.get("name", "").strip(), n_ing, n_step, pnote))
    return redirect(url_for("recipe_view", rid=rid))


@app.route("/health")
def health():
    """Must diagnose, not just succeed.

    A wrong volume mount is the likeliest deployment fault, and sqlite3.connect()
    SILENTLY CREATES an empty file when the path is wrong - so the app comes up
    looking fine and then 500s on every page. Report that state explicitly, with
    the resolved path, so the answer is in the healthcheck instead of a traceback.
    """
    try:
        n = one("SELECT COUNT(*) n FROM recipes")["n"]
    except Exception as e:
        return {"ok": False, "error": "database not usable: %s" % e,
                "db_path": db.DB_PATH,
                "hint": "The database is missing or empty at that path - check the /data mount."}, 503
    return {"ok": True, "recipes": n, "db_path": db.DB_PATH}


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8713, debug=True)
