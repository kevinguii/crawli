# syntax=docker/dockerfile:1
# Sidecar image: FastAPI + crawl4ai + Playwright Chromium.
# Build:  docker build -t crawli-sidecar crawl4ai-service
# (or just `docker compose build` from the repo root)

# Debian 12 with Python 3.11, matching prod and CI. "slim" = no compilers/docs.
FROM python:3.11-slim-bookworm

# PYTHONDONTWRITEBYTECODE: no .pyc files in the image.
# PYTHONUNBUFFERED: logs reach `docker logs` immediately instead of sitting in a buffer.
# PLAYWRIGHT_BROWSERS_PATH: shared folder for Chromium, so it isn't tied to root's home.
# PIP_NO_CACHE_DIR: don't keep pip's download cache inside the image layer.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Dependencies first, code later: Docker caches each step. Editing main.py only
# re-runs the steps after `COPY . .`; the slow installs below stay cached until
# requirements.lock changes.
COPY requirements.lock .
RUN pip install -r requirements.lock

# Download Chromium + install the Linux libraries it needs (fonts, libnss3...).
# --with-deps runs apt-get, so this must happen while we're still root.
# Version matches the playwright pin in requirements.lock.
# libatomic1 first: the `playwright` CLI runs a bundled Node.js binary that
# needs it, and slim Debian doesn't ship it ("libatomic.so.1: cannot open").
# rm -rf the apt lists in the SAME RUN, or they'd stay baked into this layer.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

# ThredUp renders through crawl4ai's UndetectedAdapter, which drives Chromium
# via `patchright` (a patched Playwright fork, pulled in by crawl4ai). patchright
# pins its OWN Chromium build, different from playwright's (1.64.4 → build 1248
# vs 1.65.3 → 1255), so playwright's download above doesn't satisfy it. Without
# this line ThredUp fails with "Executable doesn't exist at .../chromium-1248"
# and returns 0. System libs are already installed by --with-deps above.
RUN patchright install chromium

# Run as an unprivileged user: if the app is compromised, the attacker isn't root.
# -m creates /home/app, where crawl4ai keeps its ~/.crawl4ai folder.
RUN useradd --create-home --uid 1000 app
COPY --chown=app:app . .
USER app

# Documentation only: tells readers (and tools) the app listens on 8000.
# Publishing a port to your Mac is done in docker-compose.yml.
EXPOSE 8000

# Used by `docker ps`/compose to mark the container healthy. The slim image has
# no curl, so use Python's urllib. Chromium startup can take a while, hence start-period.
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"

# --host 0.0.0.0: listen on every interface. The default 127.0.0.1 only accepts
# connections from inside this same container, so the web container couldn't reach it.
# Exec form (JSON array): uvicorn is PID 1 and receives the stop signal directly.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
