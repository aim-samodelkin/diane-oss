"""FastAPI-приложение. Запуск: `uvicorn diane.api.app:app`."""

import logging
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncEngine

from diane.agent.tools import Tools
from diane.api import agent, mcp_server, miniapp
from diane.config import Settings, get_settings
from diane.db import check_db, create_engine, create_session_factory
from diane.llm.budget import budgeted_llm
from diane.llm.client import make_client
from diane.logs import install_redaction
from diane.search.embed import HttpEmbedder
from diane.storage.agent import AgentRepo
from diane.storage.items import ItemsRepo
from diane.storage.miniapp import MiniAppRepo
from diane.storage.people import PeopleRepo
from diane.storage.processing import ProcessingRepo
from diane.storage.search import SearchRepo
from diane.storage.tokens import TokensRepo

DbCheck = Callable[[], Awaitable[bool]]
log = logging.getLogger("diane.api")


def _now() -> datetime:
    return datetime.now(UTC)


def get_db_check(request: Request) -> DbCheck:
    engine: AsyncEngine = request.app.state.engine

    async def check() -> bool:
        return await check_db(engine)

    return check


class DropQuery(logging.Filter):
    """Запрос в адресе (`?query=Иван`) не попадает в журнал доступа uvicorn: в нём бывают
    имена людей и названия чатов. Остаётся путь."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            record.args = (*args[:2], args[2].split("?", 1)[0], *args[3:])
        return True


def setup_logging(settings: Settings) -> None:
    """uvicorn настраивает только свои логгеры, у корневого обработчиков нет: без этого
    INFO от `diane.*` (отказы входа, действия Mini App) не попадают в лог."""
    level = logging.getLevelNamesMapping().get(settings.log_level.upper(), logging.INFO)
    logging.basicConfig(
        level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stdout
    )
    install_redaction()
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, DropQuery) for f in access.filters):
        access.addFilter(DropQuery())


def create_app(settings: Settings | None = None) -> FastAPI:
    """`settings` None — читаются в lifespan, поэтому импорт модуля не требует DATABASE_URL."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        s = settings or get_settings()
        setup_logging(s)
        app.state.settings = s
        engine = create_engine(s.database_url.get_secret_value())
        app.state.engine = engine
        sf = create_session_factory(engine)
        app.state.items = ItemsRepo(sf)
        app.state.miniapp = MiniAppRepo(sf)
        app.state.people = PeopleRepo(sf)
        app.state.tokens = TokensRepo(sf)
        # вопрос Дайане (/ask): без ключа OpenRouter модель — заглушка, ответ запасной;
        # embedder лежит — поиск только по словам
        client = make_client(s)
        embedder = HttpEmbedder(s.embed_url)
        app.state.tools = Tools(SearchRepo(sf), AgentRepo(sf), embedder, s)
        app.state.agent_llm = budgeted_llm(s, ProcessingRepo(sf), client, app.state.clock)
        try:
            async with app.state.mcp.session_manager.run():
                yield
        finally:
            await embedder.aclose()
            if client is not None:
                await client.aclose()
            await engine.dispose()

    app = FastAPI(title="Diane", lifespan=lifespan)
    app.state.clock = _now
    if settings is not None:
        app.state.settings = settings

    @app.middleware("http")
    async def no_store(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Ответы Mini App и API агентов не кешируются. Ошибка внутри — 500 и в лог только
        тип: в тексте и traceback бывают тексты переписки, а exception_handler Starlette
        traceback всё равно отдаёт uvicorn. Обращения агентов — в журнал."""
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as e:
            log.error("api: ошибка %s на %s", type(e).__name__, request.url.path)
            response = JSONResponse({"detail": "internal_error"}, status_code=500)
        path = request.url.path
        if path.startswith((miniapp.PREFIX, agent.PREFIX)):
            response.headers["Cache-Control"] = "no-store"
        if path.startswith(agent.PREFIX):
            ms = round((time.perf_counter() - start) * 1000)
            await agent.journal(request, response.status_code, ms)
        return response

    @app.get("/health")
    async def health(db_check: Annotated[DbCheck, Depends(get_db_check)]) -> JSONResponse:
        if await db_check():
            return JSONResponse({"status": "ok", "db": "ok"})
        return JSONResponse({"status": "error", "db": "error"}, status_code=503)

    app.include_router(miniapp.router)

    @app.get(agent.OPENAPI_PATH, include_in_schema=False)
    async def agent_openapi(request: Request) -> JSONResponse:
        return JSONResponse(agent.agent_openapi(request.app))

    app.include_router(agent.router)
    app.state.mcp = mcp_server.mount(app)

    @app.get("/app", include_in_schema=False)
    async def webapp_root(request: Request) -> RedirectResponse:
        query = f"?{request.url.query}" if request.url.query else ""
        return RedirectResponse(f"/app/{query}", status_code=308)

    @app.get("/app/{path:path}", include_in_schema=False)
    async def webapp(path: str, request: Request) -> FileResponse:
        return _webapp_file(request.app.state.settings.webapp_dist, path)

    return app


def _webapp_file(dist: Path, path: str) -> FileResponse:
    """Файл сборки Mini App. Нет файла — index.html (адреса экранов), кроме assets/."""
    root = dist.resolve()
    index = root / "index.html"
    if not index.is_file():
        raise HTTPException(404)
    try:
        target = (root / path).resolve()
    except (ValueError, OSError):  # нулевой байт и прочие невозможные пути
        raise HTTPException(404) from None
    if path and target.is_relative_to(root) and target.is_file():
        # у файлов в assets/ хеш в имени — их можно кешировать навсегда
        immutable = target.parent == root / "assets"
        cache = "public, max-age=31536000, immutable" if immutable else "no-cache"
        return FileResponse(target, headers={"Cache-Control": cache})
    if path.startswith("assets/"):
        raise HTTPException(404)
    return FileResponse(index, headers={"Cache-Control": "no-cache"})


app = create_app()
