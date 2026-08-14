# syntax=docker/dockerfile:1.7
# Runtime image for the FastAPI service and the CLI. Dependency resolution is
# done by uv against the committed uv.lock, so container builds are reproducible.
FROM python:3.11-slim-bookworm AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

COPY --from=ghcr.io/astral-sh/uv:0.8.19 /uv /usr/local/bin/uv

WORKDIR /app

# Dependency layer: changes only when the lockfile changes.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-install-project --no-dev

# Application layer.
COPY sql ./sql
COPY configs ./configs
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev

RUN useradd --create-home --uid 10001 commerce && chown -R commerce:commerce /app
USER commerce

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request;urllib.request.urlopen('http://localhost:8000/health').read()"

CMD ["uvicorn", "commerce_intelligence.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
