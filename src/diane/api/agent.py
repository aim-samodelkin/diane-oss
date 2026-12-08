"""API для агентов: `/api/v1/agent/*`. Пускает по `Authorization: Bearer <токен>`.

Только чтение: те же функции, что у Mini App, зарегистрированы на этот роутер, плюс эпизод,
`/me`, поиск по словам и смыслу и вопрос Дайане (агентный цикл этапа 6). Действий с
пунктами, метками и чатами здесь нет. Токен проверяется по sha256 в `api_tokens` до
обращения к данным; лимит — на токен в минуту, у вопросов — ещё и в час. Каждое обращение с
действующим токеном — строка в `api_requests` и в логе: имя токена, метод, шаблон пути,
статус, время. Запросов, тел и текстов в журнале нет. Та же проверка — у MCP (`mcp_server.py`).
"""

import logging
import math
import time
from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated, Any, Protocol

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.openapi.utils import get_openapi
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator

from diane.api import miniapp
from diane.api.ask import AskIn, AskOut, LLMDep, ToolsDep, ask
from diane.api.ratelimit import RateLimiter
from diane.api.tokens import PREFIX as TOKEN_PREFIX
from diane.api.tokens import token_hash
from diane.miniapp.views import EpisodeView
from diane.storage.tokens import TokenInfo

log = logging.getLogger("diane.api")

PREFIX = "/api/v1/agent"
OPENAPI_PATH = f"{PREFIX}/openapi.json"


class TokenStore(Protocol):
    async def check(self, hashed: str, now: datetime) -> TokenInfo | None: ...

    async def log_request(
        self, token_id: int, method: str, route: str, status: int, duration_ms: int
    ) -> None: ...


def get_tokens(request: Request) -> TokenStore:
    tokens: TokenStore = request.app.state.tokens
    return tokens


def get_limiter(request: Request) -> RateLimiter:
    """Один лимитер на приложение; настройки читаются в lifespan, поэтому лениво."""
    state = request.app.state
    limiter: RateLimiter | None = getattr(state, "agent_limiter", None)
    if limiter is None:
        limiter = RateLimiter(state.settings.agent_rate_per_minute)
        state.agent_limiter = limiter
    return limiter


bearer = HTTPBearer(
    auto_error=False, description="Токен агента `dia_…` (выдаёт владелец на сервере)"
)


def _unauthorized() -> HTTPException:
    return HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})


async def authorize(request: Request, token: str) -> TokenInfo:
    """Токен агента → его запись; иначе HTTPException 401 или 429. Общая для роутера и MCP.
    Действующий токен кладётся в `request.state` — по нему пишется журнал."""
    if not token.startswith(TOKEN_PREFIX):
        log.info("agent: отказ: %s", "missing" if not token else "malformed")
        raise _unauthorized()
    clock: Callable[[], datetime] = request.app.state.clock
    info = await get_tokens(request).check(token_hash(token), clock())
    if info is None:
        log.info("agent: отказ: unknown_or_revoked")
        raise _unauthorized()
    request.state.agent_token = info
    _limit(get_limiter(request), info, "rate_limited")
    return info


def _limit(limiter: RateLimiter, info: TokenInfo, detail: str) -> None:
    wait = limiter.hit(info.id, time.monotonic())
    if wait is not None:
        raise HTTPException(429, detail, headers={"Retry-After": str(max(1, math.ceil(wait)))})


def check_ask_limit(request: Request, info: TokenInfo) -> None:
    """Вопрос Дайане стоит вызовов модели: отдельный лимит в час на токен, сверх — 429."""
    state = request.app.state
    limiter: RateLimiter | None = getattr(state, "agent_ask_limiter", None)
    if limiter is None:
        limiter = RateLimiter(state.settings.agent_ask_per_hour, window=3600.0)
        state.agent_ask_limiter = limiter
    _limit(limiter, info, "ask_rate_limited")


async def require_agent(
    request: Request,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> TokenInfo:
    return await authorize(request, creds.credentials if creds is not None else "")


Agent = Annotated[TokenInfo, Depends(require_agent)]

router = APIRouter(prefix=PREFIX, tags=["agent"], dependencies=[Depends(require_agent)])


class MeOut(BaseModel):
    name: str
    scope: str


@router.get("/me", summary="Кто я: имя токена и права")
async def me(info: Agent) -> MeOut:
    return MeOut(name=info.name, scope=info.scope)


@router.get("/episodes/{episode_id}", summary="Эпизод: краткое содержание, важность, сообщения")
async def episode(episode_id: int, repo: miniapp.MiniApp) -> EpisodeView:
    view = await repo.episode(episode_id)
    if view is None:
        raise HTTPException(404, "not_found")
    return view


class AgentSearchIn(BaseModel):
    """Запрос — в теле, а не в адресе: адрес пишет access-лог uvicorn. Даты — местные,
    `until` включительно. Лишние поля (`offset`, `limit` поиска шага 1) — 422, а не молча."""

    model_config = ConfigDict(extra="forbid")

    q: str = Field(max_length=200)
    person_id: int | None = None
    chat_id: int | None = None
    since: date | None = None
    until: date | None = None

    @field_validator("q")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("пустой запрос")
        return v


class AgentHit(BaseModel):
    """Эпизод (краткое содержание) или сообщение. `link` — только у супергрупп."""

    episode_id: int | None
    chat_id: int
    chat_title: str
    chat_kind: str
    message_id: int | None
    at: datetime
    text: str
    link: str | None


class AgentSearchOut(BaseModel):
    hits: list[AgentHit]
    semantic: bool  # искали ли по смыслу; False — сервис эмбеддингов недоступен


@router.post("/search", summary="Поиск по словам и смыслу; запрос в теле")
async def search(body: AgentSearchIn, tools: ToolsDep) -> AgentSearchOut:
    """Тот же гибридный поиск, что у агентного цикла: слова и смысл, слияние RRF."""
    res = await tools.search(body.q, body.person_id, body.chat_id, body.since, body.until)
    hits = [
        AgentHit(
            episode_id=h.episode_id,
            chat_id=h.chat_id,
            chat_title=h.chat_title,
            chat_kind=h.chat_kind,
            message_id=h.message_id,
            at=h.at,
            text=h.text,
            link=h.link,
        )
        for h in res.hits
    ]
    log.info("поиск агента: найдено %d, по смыслу %s", len(hits), "да" if res.semantic else "нет")
    return AgentSearchOut(hits=hits, semantic=res.semantic)


@router.post("/ask", summary="Вопрос Дайане: ответ с номерами источников")
async def ask_diane(
    request: Request, body: AskIn, info: Agent, tools: ToolsDep, llm: LLMDep
) -> AskOut:
    """Агентный цикл этапа 6. Без модели — причина и до 5 мест из поиска (`fallback`)."""
    check_ask_limit(request, info)
    state = request.app.state
    who = f"агента {info.name}"
    return await ask(body.question, tools, llm, state.settings, state.clock(), who)


# Чтение — те же функции, что у Mini App (без копий). Записи (`/action`, `/mode`,
# `/label`) сюда не регистрируются: тест перебирает маршруты.
_READS: list[tuple[str, Callable[..., Any], str, str]] = [
    ("/items", miniapp.items_list, "GET", "Пункты: обещания, просьбы, вопросы, решения, сроки"),
    ("/items/counts", miniapp.items_counts, "GET", "Счётчики открытых пунктов по вкладкам"),
    ("/items/{item_id}", miniapp.item_detail, "GET", "Пункт с эпизодом и ссылкой"),
    ("/chats", miniapp.chats_list, "GET", "Чаты: за 7 дней по числу сообщений, поиск по имени"),
    ("/chats/{chat_id}", miniapp.chat_card, "GET", "Чат и его карточка памяти"),
    ("/chats/{chat_id}/messages", miniapp.chat_messages, "GET", "Сообщения чата"),
    ("/people", miniapp.people_list, "GET", "Люди из личных чатов"),
    ("/people/{person_id}", miniapp.person_card, "GET", "Карточка человека: статистика, память"),
    ("/reports", miniapp.reports_list, "GET", "Итоги дня и недельные сводки"),
    ("/reports/{report_id}", miniapp.report, "GET", "Итог целиком"),
]
for _path, _endpoint, _method, _summary in _READS:
    router.add_api_route(_path, _endpoint, methods=[_method], summary=_summary)


def agent_openapi(app: FastAPI) -> dict[str, Any]:
    """OpenAPI только маршрутов агента, со схемой Bearer. Кешируется на приложении."""
    cached: dict[str, Any] | None = getattr(app.state, "agent_openapi", None)
    if cached is None:
        cached = get_openapi(
            title="Diane — API для агентов",
            version="1",
            description=(
                "Только чтение переписки владельца: пункты, люди, чаты, эпизоды, итоги, поиск по "
                "словам и смыслу, вопрос Дайане (`POST /ask`). Авторизация: `Authorization: "
                "Bearer dia_…`. Лимит — "
                f"{app.state.settings.agent_rate_per_minute} запросов в минуту на токен, "
                f"вопросов — {app.state.settings.agent_ask_per_hour} в час; сверх — 429 с "
                "`Retry-After`. Те же инструменты по MCP (Streamable HTTP): "
                "`/api/v1/agent/mcp`."
            ),
            routes=[r for r in router.routes if isinstance(r, APIRoute)],
        )
        app.state.agent_openapi = cached
    return cached


async def journal(request: Request, status: int, duration_ms: int) -> None:
    """Обращение с действующим токеном → `api_requests` и строка лога; 429 — только в лог.
    Сбой записи журнала ответ не ломает. Без токена — только отказ в логе (его пишет
    require_agent)."""
    info: TokenInfo | None = getattr(request.state, "agent_token", None)
    if info is None:
        return
    route = request.scope.get("route")
    # маршрут MCP — не APIRoute, Starlette не кладёт его в scope: путь ставит mcp_server
    path = route.path if isinstance(route, APIRoute) else getattr(request.state, "agent_route", "-")
    log.info("agent: %s %s %s %d %dms", info.name, request.method, path, status, duration_ms)
    if status == 429:
        return  # агент, который не ждёт Retry-After, не должен писать в базу на полной скорости
    tokens: TokenStore = request.app.state.tokens
    try:
        await tokens.log_request(info.id, request.method, path, status, duration_ms)
    except Exception as e:
        log.error("agent: журнал не записан: %s", type(e).__name__)
