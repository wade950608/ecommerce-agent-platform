# Multi-stage Dockerfile (uv builder -> slim non-root runtime)
FROM ghcr.io/astral-sh/uv:python3.12-trixie-slim AS builder
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app

RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project

COPY agent /app/agent
COPY mcp_servers /app/mcp_servers
COPY rag /app/rag
COPY prompts /app/prompts
COPY evals /app/evals
COPY data/docs /app/data/docs
COPY pyproject.toml uv.lock /app/

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev

FROM python:3.12-slim-trixie
RUN groupadd --system app && useradd --system --gid app --no-create-home app \
    && mkdir -p /app /data /app/logs \
    && chown -R app:app /app /data

COPY --from=builder --chown=app:app /app /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
WORKDIR /app
USER app

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --retries=10 \
    CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health', timeout=3)"
CMD ["uvicorn", "agent.api:app", "--host", "0.0.0.0", "--port", "8000"]
