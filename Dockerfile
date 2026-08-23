# Our Lists - single container, Flask + SQLite + waitress.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    OURLISTS_DB=/data/ourlists.db \
    OURLISTS_PHOTOS=/photos \
    OURLISTS_PORT=8713

WORKDIR /srv

COPY app/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# App code only. The database and photos arrive as MOUNTS, never baked into the
# image - a photo archive in a layer would make every rebuild slow and would put
# personal data into an image that might get copied around.
COPY app/ /srv/

VOLUME ["/data", "/photos"]
EXPOSE 8713

# Fails the container if the app cannot answer, so a broken deploy is visible in
# `docker ps` rather than silently serving errors. It ALSO requests /recipes each
# interval to keep that page's database pages in the NAS cache - see healthcheck.py
# for why, and note the verdict still comes from /health so a bad mount still reports
# itself as 503 with a diagnosis. Timeout raised to 15s to leave room for the warming
# request on a cold disk.
HEALTHCHECK --interval=60s --timeout=15s --start-period=15s --retries=3 \
  CMD ["python", "/srv/healthcheck.py"]

CMD ["python", "serve.py"]
