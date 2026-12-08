# Образ Дайаны: api, reader, worker, bot, embedder — один образ, разные команды.

# Mini App (webapp/): сборка фронта, результат — /web/dist. Раздаёт api по /app/.
FROM node:24-slim AS web
ENV COREPACK_ENABLE_DOWNLOAD_PROMPT=0
WORKDIR /web
COPY webapp/package.json webapp/pnpm-lock.yaml ./
RUN corepack enable && pnpm install --frozen-lockfile
COPY webapp/ ./
RUN pnpm build

FROM python:3.12-slim-trixie AS build
COPY --from=ghcr.io/astral-sh/uv:0.12.19 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    UV_CONCURRENT_DOWNLOADS=4 UV_HTTP_RETRIES=8
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev

FROM python:3.12-slim-trixie
# pg_dump/pg_restore и age нужны бэкапу (diane.ops.backup).
# Клиент Postgres — той же версии, что сервер (16, см. docker-compose.yml), из репозитория
# PGDG: pg_dump 17 из Debian пишет SET transaction_timeout, и восстановление в 16 падает.
ARG PG_MAJOR=16
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-common ca-certificates age \
    && /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh -y \
    && apt-get install -y --no-install-recommends postgresql-client-${PG_MAJOR} \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 diane \
    && mkdir -p /models && chown diane:diane /models
WORKDIR /app
COPY --from=build --chown=diane:diane /app /app
COPY --chown=diane:diane alembic.ini ./
COPY --chown=diane:diane migrations ./migrations
COPY --chown=diane:diane prompts ./prompts
COPY --chown=diane:diane evals ./evals
COPY --from=web --chown=diane:diane /web/dist ./webapp/dist
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
# /models — том с файлами модели эмбеддингов: пустой именованный том берёт владельца
# у этой папки, поэтому она создана выше от root и отдана diane.
USER diane
EXPOSE 8000
CMD ["uvicorn", "diane.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
