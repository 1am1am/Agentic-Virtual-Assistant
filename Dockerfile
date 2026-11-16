# CampusQuest Assistant app image (owner M1). Used by `make up` / `docker compose up` (demo laptop).
# During development only the database runs in Docker; the app runs on the host (ADR-17).
FROM python:3.12-slim

# uv from the official image (no pip install of uv, no Python download: the base image has 3.12).
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# Dependencies first: this layer is rebuilt only when pyproject.toml or uv.lock change.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev

COPY . .

RUN useradd --create-home --uid 1000 app
USER app

EXPOSE 8000

# Migrations, then one worker (APScheduler runs in-process: more workers would run every job twice).
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000 --workers 1"]
