# CampusQuest Assistant app image (owner M1). Used by `make up` / `docker compose up` (demo laptop)
# and by docker-compose.prod.yml (VPS, T1.12).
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

RUN useradd --create-home --uid 1000 app \
    && mkdir -p /app/var/evidence \
    && chown -R app:app /app/var
USER app

EXPOSE 8000

# The container does not run migrations (T1.12.4): run them as a separate step
# (`docker compose exec app alembic upgrade head` on the demo laptop, the migrate service on the VPS).
# One worker only: APScheduler runs in-process (more workers would run every job twice) and the
# in-RAM state (source links, LLM token bucket) is per process.
# The app sits behind Caddy: --proxy-headers uses its X-Forwarded-* headers, and
# --forwarded-allow-ips '*' trusts every sender. That is safe ONLY because the app service
# publishes no port, so only Caddy can reach it (a Task 5 test pins that).
# `exec` makes uvicorn the main process, so it receives the stop signal. The '*' is quoted
# because the shell would otherwise expand it to the file names of /app.
CMD ["sh", "-c", "exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips '*' --workers 1"]
