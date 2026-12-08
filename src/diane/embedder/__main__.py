"""Процесс embedder: локальная модель эмбеддингов для поиска.

    python -m diane.embedder           # сервис: POST /embed, GET /health, фоновая векторизация
    python -m diane.embedder status    # эпизоды и сообщения с вектором и в очереди (числа)

Модель грузится в фоне после старта; пока не загружена, `/health` и `/embed` отвечают 503.
Раз в EMBED_INTERVAL секунд — проход `embed_pending` (EMBED_ENABLED=false — без него).
Порт 8001 открыт только внутри docker-сети. В лог — счётчики и тип ошибки, без текстов.
"""

import argparse
import asyncio
import logging
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, suppress
from typing import Literal, Protocol

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from diane.config import Settings, get_settings
from diane.db import create_engine, create_session_factory
from diane.embedder.jobs import EmbedQueue, EmbedSkip, embed_pending
from diane.logs import install_redaction
from diane.search.embed import MAX_TEXTS, Embedder, EmbedUnavailable, LocalEmbedder
from diane.storage.search import SearchRepo

log = logging.getLogger("diane.embedder")

PORT = 8001
RESTART_PAUSE = 60.0

Sleep = Callable[[float], Awaitable[None]]


class ServiceEmbedder(Embedder, Protocol):
    def load(self) -> None: ...


class CountsQueue(EmbedQueue, Protocol):
    async def embed_counts(self, model: str, min_chars: int) -> dict[str, int]: ...


RepoFactory = Callable[[Settings], AbstractAsyncContextManager[CountsQueue]]


class EmbedRequest(BaseModel):
    kind: Literal["query", "passage"]
    texts: list[str] = Field(min_length=1, max_length=MAX_TEXTS)


class EmbedResponse(BaseModel):
    vectors: list[list[float]]


@asynccontextmanager
async def open_repo(settings: Settings) -> AsyncIterator[SearchRepo]:
    engine = create_engine(settings.database_url.get_secret_value())
    try:
        yield SearchRepo(create_session_factory(engine))
    finally:
        await engine.dispose()


async def _load(app: FastAPI, embedder: ServiceEmbedder, sleep: Sleep) -> None:
    """Грузит модель в потоке; сбой — тип в лог и новая попытка через паузу."""
    while True:
        started = time.monotonic()
        try:
            await asyncio.to_thread(embedder.load)
        except Exception as e:
            log.error("модель не загружена: %s", type(e).__name__)
            await sleep(RESTART_PAUSE)
            continue
        app.state.ready = True
        log.info("модель загружена за %.1f с", time.monotonic() - started)
        return


async def _loop(
    app: FastAPI,
    settings: Settings,
    embedder: ServiceEmbedder,
    repo_factory: RepoFactory,
    sleep: Sleep,
) -> None:
    await _load(app, embedder, sleep)
    if not settings.embed_enabled:
        log.info("фоновая векторизация выключена (EMBED_ENABLED=false)")
        return
    skip = EmbedSkip()
    async with repo_factory(settings) as repo:
        while True:
            try:
                got = await embed_pending(repo, embedder, settings, sleep, skip)
                if any(got.values()):
                    log.info(
                        "векторы: episodes=%d messages=%d skipped=%d",
                        got["episodes"],
                        got["messages"],
                        got["skipped"],
                    )
            except EmbedUnavailable as e:
                log.warning("embed unavailable: %s", e.kind)
            except Exception as e:
                # в тексте ошибок базы бывают параметры — тексты сообщений
                log.error("проход векторизации упал: %s", type(e).__name__)
            await sleep(settings.embed_interval)


def create_app(
    settings: Settings,
    embedder: ServiceEmbedder,
    repo_factory: RepoFactory,
    *,
    sleep: Sleep = asyncio.sleep,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.ready = False
        task = asyncio.create_task(_loop(app, settings, embedder, repo_factory, sleep))
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title="Diane embedder", lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.exception_handler(RequestValidationError)
    async def bad_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        # без присланных текстов: только где и что не так
        errors = [{"loc": list(e.get("loc", ())), "type": e.get("type")} for e in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)

    @app.get("/health")
    async def health() -> JSONResponse:
        if app.state.ready:
            return JSONResponse({"status": "ok", "model": settings.embed_model})
        return JSONResponse({"status": "loading"}, status_code=503)

    @app.post("/embed", response_model=None)
    async def embed(req: EmbedRequest) -> EmbedResponse | JSONResponse:
        if not app.state.ready:
            return JSONResponse({"status": "loading"}, status_code=503)
        try:
            if req.kind == "query":
                vectors = await embedder.queries(req.texts)
            else:
                vectors = await embedder.passages(req.texts)
        except EmbedUnavailable as e:
            log.warning("embed unavailable: %s", e.kind)
            return JSONResponse({"status": "error"}, status_code=503)
        except Exception as e:
            # без трейсбека: в тексте ошибки модели может быть кусок запроса
            log.error("embed failed: %s texts=%d", type(e).__name__, len(req.texts))
            return JSONResponse({"status": "error"}, status_code=500)
        return EmbedResponse(vectors=vectors)

    return app


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m diane.embedder")
    sub = p.add_subparsers(dest="command")
    sub.add_parser("status", help="эпизоды и сообщения с вектором и в очереди (числа)")
    return p


def make_embedder(settings: Settings) -> LocalEmbedder:
    return LocalEmbedder(settings.embed_model, settings.embed_cache_dir, settings.embed_threads)


async def serve(app: FastAPI) -> None:
    # 0.0.0.0 — внутри контейнера; порт не публикуется (docker-compose.yml без ports)
    config = uvicorn.Config(app, host="0.0.0.0", port=PORT, log_config=None)  # noqa: S104
    await uvicorn.Server(config).serve()


async def run(
    argv: list[str],
    settings: Settings,
    *,
    repo_factory: RepoFactory = open_repo,
    embedder_factory: Callable[[Settings], ServiceEmbedder] = make_embedder,
    sleep: Sleep = asyncio.sleep,
) -> int:
    try:
        ns = _parser().parse_args(argv)
    except SystemExit as e:
        return int(e.code) if isinstance(e.code, int) else 2
    try:
        if ns.command == "status":
            async with repo_factory(settings) as repo:
                counts = await repo.embed_counts(
                    settings.embed_model, settings.embed_message_min_chars
                )
            print(" ".join(f"{k}={v}" for k, v in counts.items()))
            return 0
        await serve(create_app(settings, embedder_factory(settings), repo_factory, sleep=sleep))
        return 0
    except Exception as e:
        log.error("команда не выполнена: %s", type(e).__name__)
        if ns.command is None:
            # без паузы docker перезапускал бы процесс каждую секунду
            await sleep(RESTART_PAUSE)
        return 1


def setup_logging(settings: Settings) -> None:
    level = logging.getLevelNamesMapping().get(settings.log_level.upper(), logging.INFO)
    logging.basicConfig(
        level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stdout
    )
    install_redaction()
    # fastembed и huggingface_hub пишут прогресс скачивания и адреса
    for name in ("httpx", "httpcore", "huggingface_hub", "fastembed"):
        logging.getLogger(name).setLevel(max(level, logging.WARNING))


def main() -> int:
    settings = get_settings()
    setup_logging(settings)
    return asyncio.run(run(sys.argv[1:], settings))


if __name__ == "__main__":
    sys.exit(main())
