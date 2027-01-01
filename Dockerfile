# Multi-stage production container for Data Incident Investigator
FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
COPY docs ./docs
COPY dbt_project ./dbt_project

RUN uv sync --locked --no-dev --extra server --extra otel

FROM python:3.12-slim AS runtime

RUN useradd --create-home --shell /usr/sbin/nologin dii
WORKDIR /app

COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/src /app/src
COPY --from=builder /app/docs /app/docs
COPY --from=builder /app/dbt_project /app/dbt_project
COPY demo ./demo

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DBT_SEND_ANONYMOUS_USAGE_STATS=false

USER dii
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/.well-known/oauth-protected-resource', timeout=3)"

CMD ["dii-mcp", "--cases-dir", "/app/demo", "--host", "0.0.0.0", "--port", "8000"]
