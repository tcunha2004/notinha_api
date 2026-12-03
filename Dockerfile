# API image for the Lightsail box (deploy/docker-compose.yml). Build from notinha_api/.
FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY db ./db
ENV PATH="/app/.venv/bin:$PATH" PYTHONPATH=/app/src
# One process: upload jobs run as BackgroundTasks inside it, and each process has its own Postgres pool.
CMD ["uvicorn", "api.main:api", "--host", "0.0.0.0", "--port", "8000"]
