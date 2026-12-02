# TrueScale backend image.
# Build from the REPOSITORY ROOT (it needs demo/recordings too):
#   docker build -f agent-service/Dockerfile -t truescale-backend .
#
# The base image's Playwright version must equal the one in agent-service/uv.lock
# (1.65.2), so the Chromium it ships is the one the Python package expects.
FROM mcr.microsoft.com/playwright/python:v1.65.2-noble

# uv installs the exact versions from uv.lock (requirements.txt is not used).
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PYTHONUNBUFFERED=1

# Same layout as the repo: app/demo/replay.py finds the recordings at
# <repo root>/demo/recordings, so the repo root is /srv here.
WORKDIR /srv/agent-service

# Dependencies first, so a code change doesn't reinstall them.
COPY agent-service/pyproject.toml agent-service/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY agent-service/app ./app
COPY demo/recordings /srv/demo/recordings

ENV PATH="/opt/venv/bin:$PATH"
EXPOSE 8765

# Linux's default event loop works for both psycopg and Playwright,
# so the Windows-only --loop flag isn't needed here.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8765"]