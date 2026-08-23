# -*- coding: utf-8 -*-
"""Container healthcheck, and the cache warmer that keeps /recipes quick.

TWO JOBS, and they are deliberately kept separate.

1. THE VERDICT comes from /health, never from /recipes. /health reports a bad database
   mount as 503 with the resolved path, so `docker inspect` shows a diagnosis rather
   than "unhealthy". Losing that was the reason not to simply repoint the healthcheck.

2. THE WARMING comes from requesting /recipes, and it is FIRE AND FORGET - any failure
   here is swallowed, because a slow page must never be able to mark the container
   unhealthy. Measured on the NAS 2026-08-22: a /recipes page not read recently takes
   ~1.0s against ~0.03s warm, and pass 2 over eight distinct pages was ~10x faster than
   pass 1 on every one of them. That is the Synology reading table and index pages off
   disk. Requesting the page each interval keeps that working set in the page cache.
   /plan pays the same cost for the same reason - it joins to recipes - and this warms
   it too, since both read the same pages.
"""
import os, sys, urllib.request

BASE = "http://127.0.0.1:%s" % os.environ.get("OURLISTS_PORT", "8713")

try:
    ok = urllib.request.urlopen(BASE + "/health", timeout=4).status == 200
except Exception as e:
    print("healthcheck: /health did not answer: %s" % e, file=sys.stderr)
    sys.exit(1)

try:
    urllib.request.urlopen(BASE + "/recipes", timeout=8).read()
except Exception:
    pass          # warming only - never fail the container over it

sys.exit(0 if ok else 1)
