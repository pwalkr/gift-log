FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DB_PATH=/data/gifts.db \
    TZ=UTC

# tzdata so TZ=America/New_York etc. works for the nightly backup time
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# Fully pinned (generated from requirements.in), so every build gets the same versions.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY static ./static
COPY scripts ./scripts

RUN useradd --uid 1000 --create-home giftlog \
 && mkdir -p /data && chown giftlog:giftlog /data
USER giftlog
VOLUME /data
EXPOSE 8000

HEALTHCHECK --interval=60s --timeout=5s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"

# One worker on purpose: SQLite + the in-process backup scheduler.
CMD ["uvicorn", "app.main:app_factory", "--factory", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
