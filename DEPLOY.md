# Deploying Our Lists to a Synology NAS

This guide assumes the pattern of **one shared `docker-compose.yml` at the root of the
docker folder**, covering every containerised app on the box. If that is your setup too:

⛔ **READ THIS FIRST — THE SHARED COMPOSE FILE IS THE WHOLE TRAP.**

It is **not** a Container Manager project, and this project's own
`compose-service-fragment.yml` is **reference only — `docker compose` never reads it.**

Two consequences, and both bite silently:

1. **Every rebuild must NAME THE SERVICE.** `docker compose up -d --build` with no service
   name **recreates every other container on the NAS.** Always `... up -d --build ourlists`.
2. **Adding this app means editing the shared file**, not adding a new one. Paste the
   `ourlists:` block from `compose-service-fragment.yml` into its `services:` section.

---

## What goes where

| Thing | Path on the NAS | Notes |
|---|---|---|
| Code + Dockerfile | `/volume1/docker/ourlists/` | this repo |
| Database | `/volume1/docker/ourlists/data/ourlists.db` | **the only live state — back this up** |
| Photos | `/volume1/docker/ourlists/photos/` | your recipe images, mounted **writable** so the recipe edit page can upload. Uploaded photos live ONLY here. |
| Port | `8713` | the app default; pick any free port on your box. |

**Photos IMPORTED from an AnyList export are archival** — they never change, and they can be
regenerated from the export archive.

⚠️ **Photos UPLOADED through the recipe edit page are not.** They exist only in
`/volume1/docker/ourlists/photos/` and no export can rebuild them, so that directory holds
live state as well as archive — "the database is the only thing worth backing up" is not
true here. Make sure your NAS backup task covers it, and do not treat it as disposable.

---

## First install

1. **Copy the project to the NAS** (File Station, `scp`, or a mounted share) into
   `/volume1/docker/ourlists/`. You need `Dockerfile` and `app/`. You do **not** need
   `export/` on the NAS — it is the archive and stays on the PC.

2. **Copy the database into place:**
   ```
   /volume1/docker/ourlists/data/ourlists.db
   ```
   from the database you built on your PC — `app/import_anylist.py` against your AnyList
   export, or `app/sample_data.py` for a starter set.

3. **Copy the photos into place** (skip if you have none yet):
   ```
   /volume1/docker/ourlists/photos/
   ```
   Copy the **files**, not a folder-inside-a-folder — the app expects `/photos/<id>.jpg`.

4. **Add the service to the SHARED compose file.** SSH to the NAS, open the shared file, and
   paste the `ourlists:` block from `compose-service-fragment.yml` into `services:`,
   preserving its two-space indentation. Sanity-check the whole file before building:
   ```
   cd /volume1/docker
   sudo docker compose config >/dev/null && echo "compose file is valid"
   ```
   ⛔ If that errors, **fix it before going further** — a broken shared file blocks every
   other app on the NAS, not just this one.

5. **Build and start ONLY this service:**
   ```
   cd /volume1/docker
   sudo docker compose up -d --build ourlists
   ```
   ⛔ **The trailing `ourlists` is not optional.** Without it every container on the NAS is
   recreated.

6. **Verify it actually came up** — do not skip this, `up -d` returns success for a
   container that then crashes:
   ```
   sudo docker compose ps ourlists
   sudo docker compose logs --tail=40 ourlists
   curl -s http://localhost:8713/health
   ```
   A healthy container prints `Our Lists: database OK - <N> recipes, <N> lists` in the logs
   and `/health` returns `{"ok": true, "recipes": <N>, "db_path": "/data/ourlists.db"}`,
   with counts matching the database you copied in.

   ⛔ **If the `/data` mount is wrong, the container REFUSES TO START and says why** —
   `STARTUP ABORTED: database file does not exist: /data/ourlists.db`. That is deliberate:
   `sqlite3.connect()` silently *creates* an empty file rather than erroring, so without
   this check a bad mount would produce a container that starts cleanly and then fails on
   every page. **A failed start here means step 2, not a code fault.** If the container is
   somehow running with a broken database anyway, `/health` answers **503** with the
   resolved path and a hint rather than a stack trace.

7. **Open it from a phone on the LAN:** `http://<nas-ip>:8713`. For remote access use a VPN
   such as WireGuard — see the README's security section before exposing it any other way.

---

## Updating after a code change

⛔ **STEP 1 IS COPYING THE FILES, AND IT IS EASY TO SKIP.** The NAS builds from
`/volume1/docker/ourlists/`, not from your working copy on the PC. `--build` rebuilds the
image from whatever is on the NAS, so **a rebuild without a copy silently rebuilds the OLD
code and succeeds** — the most convincing kind of failure, because everything reports healthy.

1. **Copy the changed files** from your working copy to `/volume1/docker/ourlists/`,
   keeping the same paths. Copying the whole `app/` folder plus `Dockerfile` is always safe;
   an `export/` archive is never needed on the NAS. `data/` and `photos/` are mounted
   volumes — **do not overwrite them**, or you will replace the live database with your
   local copy and lose everything added since.

2. **Rebuild, naming the service:**
   ```
   cd /volume1/docker
   sudo docker compose up -d --build ourlists      # NAME THE SERVICE
   sudo docker compose logs --tail=30 ourlists
   curl -s http://localhost:8713/health
   ```

3. **Confirm the new code is actually running**, rather than assuming the build implies it.
   Pick something only the new version does and check for it — a new route answering, or a
   new line in the startup log.

**Static files are baked in by `COPY app/ /srv/`**, so a CSS or template change needs a
rebuild *and* a hard refresh in the browser (Ctrl+Shift+R) — otherwise the old stylesheet is
served from cache and the change looks like it failed.

**The database is NOT touched by a rebuild.** It lives in the mounted volume, so code updates
never risk your data.

---

## Performance note

**`/recipes` is fast, but only once its database pages are in the NAS cache.** Measured
2026-08-22 from off-box: eight distinct library pages took 0.073-0.405s on first read and
0.015-0.037s immediately after — about 10x, on every page. `/health` after four minutes idle
answered in 0.029s while `/recipes` took 1.069s, so this is not the container waking up; it
is which pages of the database file get touched. `/plan` pays it too, because it joins to
`recipes`.

Two things address it, and both are already in the image:

1. `idx_recipes_grid` makes the library query index-only, so it reads no table page. Built
   automatically at startup on an existing database.
2. The healthcheck requests `/recipes` every 60s, keeping the pages resident.

**If the page ever feels slow again, measure before changing code.** The server-side cost of
`/recipes` is about 2 ms — queries and template together — so anything above that is I/O or
network, not the app.

---

## Backup and restore

✅ **Routine backup is simplest at the folder level: a NAS backup task that covers all of
`/volume1/docker` includes `data/ourlists.db` and the photos the moment the app is deployed
there, with nothing to register per app.** Check yours actually covers that tree.

The commands below are for a **deliberate point-in-time snapshot** — before a schema change,
a bulk edit, or a re-import — not for routine safety.

**The file that matters most:** `/volume1/docker/ourlists/data/ourlists.db`. Uploaded
photos in `photos/` matter too and cannot be regenerated; the imported ones can.

```
sudo docker compose stop ourlists
cp /volume1/docker/ourlists/data/ourlists.db /volume1/backups/ourlists-$(date +%F).db
sudo docker compose start ourlists
```

Stopping first is the safe form — SQLite can be copied live, but a copy taken mid-write can
land mid-transaction. To restore, stop the container, drop the file back, start it.

**A rebuild from scratch is always possible** as long as you keep your AnyList export
archive — `app/import_anylist.py` rebuilds the database from it in about a minute.

---

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Every other container restarted | You omitted the service name on `up --build`. Nothing is broken; they came back. Always name it. |
| Container exits immediately, logs say `STARTUP ABORTED` | The `/data` mount is empty or wrong. The message names the exact path it looked at. Put `ourlists.db` there (step 2) and rebuild. **This is the check working, not a failure.** |
| `/health` returns 503 with `"ok": false` | Same cause, caught at request time instead of startup. The body carries the resolved `db_path` — compare it to the volume line in the shared compose file. |
| Uploading a photo says the directory is read-only | The photos volume has `:ro` on it in the shared compose file. Remove it and recreate the container with `sudo docker compose up -d ourlists`. |
| Recipe pages load but every image is blank | `/photos` mount is wrong, or photos were copied as a nested folder. The app expects `/photos/<id>.jpg`. |
| CSS change did nothing | Rebuild happened but the browser cached the stylesheet. Ctrl+Shift+R. |
| Container restarts in a loop | `sudo docker compose logs ourlists`. A Python traceback here is a code fault, not a Docker one. |
| Port 8713 already in use | Something else claimed it. Change **both** sides of the ports line and the `OURLISTS_PORT` env var. |

---

## What this deployment deliberately does not do

- **No authentication.** See the README security section before exposing this anywhere.
- **No HTTPS.** Plain HTTP on the LAN; WireGuard provides the encryption for remote use.
- **No backup logic of its own.** A NAS backup task covering `/volume1/docker` catches the
  database and photos automatically; the manual snapshot above is for a deliberate
  point-in-time copy before a risky change, not for routine safety.
