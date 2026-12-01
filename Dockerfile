# One container: web server (UI, sign-in, tokens, fallback) + LiveKit agent worker
# + headless Chromium for EspoCRM. The base image ships the matching browsers.
FROM mcr.microsoft.com/playwright/python:v1.65.2-noble

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HEADLESS=true \
    WEB_HOST=0.0.0.0 \
    WEB_PORT=8080

WORKDIR /srv
# Installed straight into the image's Python: the base image has no `venv` module, and a
# single-purpose container doesn't need one. (Ubuntu marks system Python as "externally
# managed", hence --break-system-packages.)
COPY requirements.txt .
RUN python -m pip install --break-system-packages -r requirements.txt

COPY run.py pyproject.toml ./
COPY app ./app

# Accounts, history and imports live in SQLite here. Mount a persistent disk at
# /srv/data, or they reset on every redeploy.
ENV DATA_DIR=/srv/data
RUN mkdir -p /srv/data

# Runs as root: Railway/Render mount persistent disks owned by root, so a non-root user
# couldn't write the database. Chromium runs without its sandbox either way (Playwright default).
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", os.environ.get(\"WEB_PORT\", \"8080\"))}/healthz')"

# --voice: web server + agent worker. Without LiveKit keys it serves the
# browser-voice fallback only.
CMD ["python", "run.py", "--voice", "--headless"]
