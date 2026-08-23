# Our Lists

Self-hosted shopping lists, recipe library, and meal planning. Built to replace AnyList for
one household, so the data lives somewhere its owner can reach it.

Flask + SQLite + waitress in a single container. No accounts, no cloud, no telemetry.

---

## ⛔ Security — read this before exposing it anywhere

**This application has NO AUTHENTICATION and binds to all interfaces.** Anyone who can reach
the port can read every recipe and list, add and delete items, and change the meal plan.

That is a **deliberate and correct trade-off on a private LAN behind WireGuard**, which is
how it is deployed. It is a **genuine hazard the moment it is port-forwarded, placed on a
public IP, or exposed through a reverse proxy without auth in front of it.** There is no
login to bypass because there is no login.

**If you are shortening this README, do not shorten this section.**

Related, and equally deliberate:

- **No HTTPS.** Traffic is plain HTTP. WireGuard supplies the encryption for remote use.
- **The URL importer fetches arbitrary addresses you paste.** It only reads recipe metadata
  and never executes page scripts, but it will make an outbound request to whatever you give
  it. Do not paste addresses you would not open in a browser.
- **Image download follows an address a PAGE supplied**, which is a wider door than one you
  typed yourself. It is opt-in per import — untick the box and nothing is requested — and
  what comes back is accepted only if the bytes really are an image.
- **`OURLISTS_SECRET` only signs flash messages.** There are no sessions and no logins, so
  leaving it unset (a random value per start) costs nothing.

---

## What it does

- **Lists** — grouped by store aisle in a configurable walking order, with the whole row as
  the tap target so it works one-handed in a shop. Check off, delete, clear the cart.
- **Recipes** — full-text search across names, ingredients and steps; collection filtering;
  photos; prep and cook times; the original source link.
- **Add to list** — tick ingredients on a recipe and send them to any list. The list item
  remembers which recipe it came from.
- **Meal plan** — a week view, navigable forwards and backwards, with optional meal labels.
- **Import by URL** — paste a recipe page, it reads the page's own structured data and shows
  you an editable form before anything is saved. Reads JSON-LD first, then falls back to
  schema.org microdata. Offers to download the page's photo, as a checkbox you tick.
- **Write and edit recipes by hand** — create one from nothing, or correct any recipe:
  name, times, servings, rating, source, note, ingredients, steps, collections, photo.
  Deleting is behind a fold on the edit page. A recipe on the meal plan keeps its name
  there after deletion, so the six-year eating record does not develop holes.

---

## Layout

```
app/
  app.py              routes
  db.py               SQLite access
  schema.sql          11 tables; comments explain WHY each shape is what it is
  import_anylist.py   one-time import of an AnyList export archive
  sample_data.py      seeds a small sample database - try the app with no export
  recipe_import.py    schema.org recipe parser (JSON-LD + microdata) and image fetch
  serve.py            production entrypoint (waitress); creates missing indexes
  healthcheck.py      container healthcheck, and the cache warmer for /recipes
  templates/  static/       recipe_form.html serves create AND edit
export/               NOT in this repo - your AnyList archive goes here (JSON + photos)
Dockerfile
compose-service-fragment.yml   paste into the SHARED compose file - not deployed itself
DEPLOY.md             Synology deployment, and the shared-compose trap
```

## Running it locally

```
pip install -r app/requirements.txt
python app/sample_data.py             # six sample recipes, a list, a meal plan
python app/serve.py                   # http://localhost:8713
```

Or, to bring your own data in, place your AnyList export at `export/` and run
`python app/import_anylist.py` instead of the sample seed.

Both seeding scripts **refuse to run against an existing database** (`import_anylist.py`
accepts `--force`), and both **verify every count against the source before committing** — a
mismatch rolls the transaction back and deletes the half-built file rather than leaving it.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `OURLISTS_DB` | `app/data/ourlists.db` | database path |
| `OURLISTS_PHOTOS` | `export/photos` | directory the recipe images are served from |
| `OURLISTS_PORT` | `8713` | listen port |
| `OURLISTS_SECRET` | random per start | flash-message signing only |

## Notes on the data

- **Durations are stored in seconds**, which is the unit the source used. The views convert.
- **Servings is free text** (`4 to 6 servings`, `12 Servings`) because that is how it arrives.
- **Ingredients keep the raw line as well as the parsed quantity and name**, because the
  source's own parse is sometimes wrong and the raw text is the only reliable fallback.
- **The library grid is served entirely from an index and reads no table row.** The query
  selects only `id`, `name` and `photo_file`, which is exactly what the grid template uses,
  and `idx_recipes_grid` carries all three. Adding a fourth column to that query silently
  costs the covering plan; `EXPLAIN QUERY PLAN` must say `SCAN r USING COVERING INDEX`.
  This is not micro-optimisation — measured on the NAS, a slice of the recipes table not
  read recently took ~1.0s against ~0.03s warm, because it comes off a spinning disk.
- **The healthcheck also warms `/recipes` every 60 seconds**, so that working set stays in
  the NAS page cache. The pass/fail verdict still comes from `/health`, which is the only
  endpoint that can report a bad mount as a diagnosis rather than a stack trace.
- **`serve.py` creates missing indexes at startup**, `IF NOT EXISTS`, so a database built by
  an older import picks them up on the next restart. Indexes only; it never touches data,
  and a failure there logs and continues rather than refusing to start.
- **Editing rewrites the search index by hand.** `recipes_fts` is contentless, so SQLite
  keeps no copy of the indexed text and a delete has to hand the ORIGINAL values back.
  `fts_row()` in `app.py` rebuilds them exactly as `import_anylist.py` builds them; the two
  must change together or search will keep returning a word the recipe no longer contains.
- **Recipe ids are the original AnyList UUIDs**, so re-importing the archive updates rather
  than duplicates. Names are not unique — 65 are shared by more than one recipe.

## Known limits

- **Sites that block automated fetches** (HTTP 403) cannot be imported by URL. The importer
  says so and offers the manual form rather than failing quietly. Which sites block is not
  stable: AllRecipes returned 403 when this was built on 2026-08-22 and imported fine when
  retested the same day. Retry before believing a site is closed to you.
- **Microformats (`hrecipe`) are not read** — only JSON-LD and microdata. Found in the wild
  on older blog posts, Smitten Kitchen's 2008 archive among them.
- ⚠️ **The microdata parser has no live confirmation.** It passes 16 checks against fixtures
  and a real HTTP server, but of 21 real recipe pages tried on 2026-08-22, every one that
  parsed used JSON-LD and not one used microdata. The path is exercised; it is not
  battle-tested. Treat a microdata import as unproven until a real page goes through it.
- **Downloaded images are identified by their CONTENT, never by the address or the
  `Content-Type` header.** A server can label anything `image/jpeg` and a URL ending `.jpg`
  proves nothing, so the first bytes must match JPEG, PNG, WEBP or GIF or the file is
  refused. 8 MB cap, and the file is always named after the recipe id.
- **A failed image download never costs you the recipe.** It saves, without a photo, and the
  message says what went wrong.
- **Photo upload needs the photo directory mounted writable**, which it now is. If it is ever
  remounted `:ro`, uploads fail with a plain message saying exactly that, not a traceback,
  and everything else on the edit page keeps working.
- **Ingredients are edited as raw lines.** The parsed `quantity`/`name` columns are not
  re-derived on save, because the source's own parse was wrong often enough that the raw
  line is the thing worth trusting. An edited ingredient carries no parsed quantity.
- **No multi-user support and no sharing.** One household, one database, deliberately.
