"""MCP-сервер Дайаны для агентов (Hermes): `/api/v1/agent/mcp`, Streamable HTTP.

Без сессий, ответы JSON — каждый POST самостоятельный. Вход — тот же Bearer-токен, что у
API агентов (`agent.authorize`): 401 и 429 до MCP, обращение — строка в `api_requests`.
Инструменты — тонкие обёртки над `diane.agent.tools.ToolBox` и `ask()` этапа 6, только
чтение. В лог — имя токена и имя инструмента; аргументов и ответов там нет. Ошибка внутри
инструмента — в лог только её тип, агенту — `internal_error`.
"""

import logging
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from datetime import date
from functools import wraps
from typing import Annotated, Literal, ParamSpec, TypeVar

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field, ValidationError
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from diane.agent.tools import ToolBox
from diane.agent.types import EpisodeDetail, ItemRef, PersonBrief, PersonRef
from diane.api import agent
from diane.api.ask import AskIn, AskOut, ask
from diane.storage.tokens import TokenInfo

log = logging.getLogger("diane.api")

PATH = f"{agent.PREFIX}/mcp"

INSTRUCTIONS = (
    "Дайана — память Telegram-переписки владельца: эпизоды, люди, обещания, просьбы, вопросы. "
    "Только чтение. Вопрос своими словами — ask_diane: Дайана сама поищет и ответит со "
    "ссылками на переписку. Остальные инструменты отдают сырые данные: search — места в "
    "переписке, episode — эпизод целиком, find_people и person_brief — люди, open_items — "
    "открытые пункты. Даты — местные, YYYY-MM-DD."
)

# Запрос, в котором идёт вызов: токен и приложение. Ставит Endpoint до передачи в MCP.
_call: ContextVar[tuple[Request, TokenInfo]] = ContextVar("diane_mcp_call")

P = ParamSpec("P")
R = TypeVar("R")


def _current() -> tuple[Request, TokenInfo]:
    try:
        return _call.get()
    except LookupError:
        raise ToolError("unauthorized") from None


def _guarded(name: str) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    """Лог «кто вызвал что» и ошибки без текстов: тип в лог, агенту — internal_error."""

    def wrap(fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        @wraps(fn)
        async def inner(*args: P.args, **kwargs: P.kwargs) -> R:
            _, info = _current()
            log.info("mcp: %s: %s", info.name, name)
            try:
                return await fn(*args, **kwargs)
            except ToolError:
                raise
            except Exception as e:
                log.error("mcp: %s: ошибка %s", name, type(e).__name__)
                raise ToolError("internal_error") from None

        return inner

    return wrap


def _tools() -> ToolBox:
    request, _ = _current()
    tools: ToolBox = request.app.state.tools
    return tools


Kind = Literal["mine", "theirs", "wait", "all"]
Day = Annotated[date | None, Field(description="Местная дата YYYY-MM-DD")]
PersonId = Annotated[int | None, Field(description="id человека из find_people")]
ChatId = Annotated[int | None, Field(description="id чата")]


def build() -> MCPServer:
    """Сервер с инструментами. Приложение и токен берутся из запроса (`_call`)."""
    server = MCPServer(name="diane", title="Дайана", instructions=INSTRUCTIONS, version="1")

    @server.tool(
        description=(
            "Вопрос Дайане о переписке владельца своими словами. Ответ — текст с номерами [1], "
            "[2] и источники: чат, дата, ссылка (у супергрупп), цитата. fallback=true — "
            "модель недоступна, в sources — места из поиска. Лимит вопросов в час на токен."
        )
    )
    @_guarded("ask_diane")
    async def ask_diane(
        question: Annotated[str, Field(description="Вопрос, до 1000 символов")],
    ) -> AskOut:
        request, info = _current()
        try:
            q = AskIn(question=question).question
        except ValidationError:
            raise ToolError("invalid_question: пустой или длиннее 1000 символов") from None
        try:
            agent.check_ask_limit(request, info)
        except HTTPException as e:
            wait = (e.headers or {}).get("Retry-After", "?")
            raise ToolError(f"ask_rate_limited: retry_after={wait}") from None
        state = request.app.state
        llm = state.agent_llm
        return await ask(q, _tools(), llm, state.settings, state.clock(), f"агента {info.name}")

    @server.tool(
        description=(
            "Поиск в переписке по словам и смыслу. Попадание — эпизод (краткое содержание) "
            "или сообщение: чат, дата, текст до 300 символов, ссылка у супергрупп. "
            "semantic=false — искали только по словам."
        )
    )
    @_guarded("search")
    async def search(
        query: Annotated[str, Field(description="Что искать, до 200 символов")],
        person_id: PersonId = None,
        chat_id: ChatId = None,
        since: Day = None,
        until: Annotated[date | None, Field(description="Местная дата, включительно")] = None,
    ) -> agent.AgentSearchOut:
        try:
            body = agent.AgentSearchIn(
                q=query, person_id=person_id, chat_id=chat_id, since=since, until=until
            )
        except ValidationError:
            raise ToolError("invalid_query: пустой или длиннее 200 символов") from None
        return await agent.search(body, _tools())

    @server.tool(description="Эпизод целиком: чат, время, краткое содержание, сообщения.")
    @_guarded("episode")
    async def episode(
        episode_id: Annotated[int, Field(description="id эпизода из search")],
    ) -> EpisodeDetail:
        found = await _tools().episode(episode_id)
        if found is None:
            raise ToolError("not_found")
        return found

    @server.tool(description="Люди из личных чатов владельца по имени или username.")
    @_guarded("find_people")
    async def find_people(
        name: Annotated[str, Field(description="Имя, фамилия или username")],
    ) -> list[PersonRef]:
        return await _tools().find_people(name)

    @server.tool(
        description=(
            "Справка о человеке: карточка памяти, статистика переписки, открытые пункты, "
            "последние эпизоды."
        )
    )
    @_guarded("person_brief")
    async def person_brief(
        person_id: Annotated[int, Field(description="id человека из find_people")],
    ) -> PersonBrief:
        found = await _tools().person_brief(person_id)
        if found is None:
            raise ToolError("not_found")
        return found

    @server.tool(
        description=(
            "Открытые пункты: mine — обещания владельца, theirs — обещания владельцу, "
            "wait — просьбы "
            "и вопросы к владельцу, all — все. Можно сузить человеком или чатом."
        )
    )
    @_guarded("open_items")
    async def open_items(
        kind: Kind = "all", person_id: PersonId = None, chat_id: ChatId = None
    ) -> list[ItemRef]:
        return await _tools().items(person_id, chat_id, kind)

    server.streamable_http_app(
        json_response=True,
        stateless_http=True,
        # Защита от DNS rebinding нужна серверам на localhost без входа; здесь вход по
        # Bearer-токену, который браузер сам не подставит.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return server


class Endpoint:
    """ASGI-маршрут `/api/v1/agent/mcp`: токен и лимит как у API агентов, затем MCP."""

    def __init__(self, server: MCPServer) -> None:
        self.server = server

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        token = token.strip() if scheme.lower() == "bearer" else ""
        request.state.agent_route = PATH  # для журнала, в том числе при 429
        try:
            info = await agent.authorize(request, token)
        except HTTPException as e:
            response = JSONResponse({"detail": e.detail}, e.status_code, headers=e.headers)
            await response(scope, receive, send)
            return
        reset = _call.set((request, info))
        try:
            await self.server.session_manager.handle_request(scope, receive, send)
        finally:
            _call.reset(reset)


def mount(app: FastAPI) -> MCPServer:
    """Маршрут MCP на приложении. `session_manager.run()` входит в lifespan приложения."""
    server = build()
    # Route с ASGI-объектом вместо функции: Starlette отдаёт ему scope как есть
    # Только POST: без сессий GET открыл бы SSE-поток, который не закрывается и держит
    # перезапуск `api`. На GET и DELETE Starlette отвечает 405 — спецификация это допускает.
    route = Route(PATH, Endpoint(server), methods=["POST"])
    app.router.routes.append(route)
    return server
