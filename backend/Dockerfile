# One image for both services. The command decides which one runs:
#   nexusmind-api    (FastAPI)
#   nexusmind-worker (Kafka worker)

# ---- Stage 1: build the virtualenv ----
FROM python:3.12-slim AS builder

# Pin the uv version so builds are repeatable
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Dependencies first (cached until pyproject.toml or uv.lock change). Lockfile only.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# Then our own code, installed as a normal (non-editable) package
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

# ---- Stage 2: runtime ----
FROM python:3.12-slim AS runtime

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Non-root user
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=builder --chown=app:app /app/.venv ./.venv
# Alembic needs these to run migrations from this image
COPY --chown=app:app alembic.ini ./
COPY --chown=app:app migrations ./migrations

USER app

# Default: the API. Compose overrides it for the worker.
EXPOSE 8080
CMD ["nexusmind-api"]
