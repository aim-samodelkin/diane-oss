"""API Mini App: `/api/v1/app/*`. Пускает только владельца по Telegram `initData`.

Каждый запрос несёт `Authorization: tma <initData>`. Без валидной подписи — 401 до
обращения к базе. В лог — только причина отказа; тексты и `initData` не пишем.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, fields
from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal, Protocol
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator, model_validator

from diane.api.ask import AskIn, AskOut, LLMDep, ToolsDep, ask
from diane.config import Settings
from diane.items import ItemAction
from diane.miniapp.auth import InitDataError, check_init_data
from diane.miniapp.views import (
    EpisodeView,
    ItemDetail,
    MessageView,
    PersonView,
    ReportView,
    SearchHit,
)
from diane.people.stats import Stats
from diane.storage.items import ActionResult
from diane.views import ChatView, ItemView
from diane.views import PersonView as PeopleView

log = logging.getLogger("diane.api")

PREFIX = "/api/v1/app"
SCHEME = "tma "


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_clock(request: Request) -> Callable[[], datetime]:
    clock: Callable[[], datetime] = request.app.state.clock
    return clock


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
Direction = Literal["before", "after", "around"]


class MiniAppStore(Protocol):
    async def item_detail(self, item_id: int) -> ItemDetail | None: ...

    async def episode(self, episode_id: int) -> EpisodeView | None: ...

    async def items(
        self,
        types: list[str] | None,
        closed: bool,
        chat_id: int | None,
        offset: int,
        limit: int,
        person_id: int | None = None,
        archived: bool = False,
    ) -> tuple[list[ItemView], int]: ...

    async def priorities(
        self,
        tab: Literal["focus", "unanswered"],
        now: datetime,
        recent: timedelta,
        due_days: int,
        chat_id: int | None,
        person_id: int | None,
        offset: int,
        limit: int,
    ) -> tuple[list[ItemView], int]: ...

    async def open_counts(
        self, chat_id: int | None, person_id: int | None, today: date
    ) -> dict[str, tuple[int, int, int]]: ...

    async def messages(
        self, chat_id: int, anchor: int | None, direction: Direction, limit: int
    ) -> list[MessageView]: ...

    async def people(
        self, query: str | None, now: datetime, offset: int, limit: int
    ) -> tuple[list[PersonView], int]: ...

    async def person(self, person_id: int, now: datetime) -> PersonView | None: ...

    async def person_weeks(
        self, person_id: int, now: datetime, tz: ZoneInfo, weeks: int
    ) -> list[tuple[date, int, int]]: ...

    async def reports(self, offset: int, limit: int) -> tuple[list[ReportView], int]: ...

    async def report(self, report_id: int) -> ReportView | None: ...

    async def search(
        self,
        q: str,
        chat_id: int | None,
        since: datetime | None,
        until: datetime | None,
        offset: int,
        limit: int,
        person_id: int | None = None,
    ) -> tuple[list[SearchHit], int]: ...


class ItemsStore(Protocol):
    async def apply(
        self, item_id: int, action: ItemAction, now: datetime, snooze_days: int | None = None
    ) -> ActionResult: ...

    async def chats(
        self, query: str | None, since: datetime, offset: int, limit: int
    ) -> tuple[list[ChatView], int]: ...

    async def chat(self, chat_id: int, since: datetime) -> ChatView | None: ...

    async def set_chat_mode(self, chat_id: int, mode: str) -> ChatView | None: ...


class PeopleStore(Protocol):
    """PeopleRepo этапа 5: статистика из `contact_stats`, карточка из `memory_people`."""

    async def person(self, chat_id: int) -> PeopleView | None: ...

    async def set_label(self, chat_id: int, label: str | None) -> PeopleView | None: ...

    async def card(
        self, kind: Literal["person", "chat"], target_id: int
    ) -> tuple[str, datetime] | None: ...


def get_miniapp_repo(request: Request) -> MiniAppStore:
    repo: MiniAppStore = request.app.state.miniapp
    return repo


def get_items_repo(request: Request) -> ItemsStore:
    repo: ItemsStore = request.app.state.items
    return repo


def get_people_repo(request: Request) -> PeopleStore:
    repo: PeopleStore = request.app.state.people
    return repo


MiniApp = Annotated[MiniAppStore, Depends(get_miniapp_repo)]
People = Annotated[PeopleStore, Depends(get_people_repo)]
Items = Annotated[ItemsStore, Depends(get_items_repo)]
Clock = Annotated[Callable[[], datetime], Depends(get_clock)]


def require_owner(
    request: Request,
    settings: SettingsDep,
    clock: Annotated[Callable[[], datetime], Depends(get_clock)],
) -> int:
    token = settings.telegram_bot_token
    owner = settings.owner_telegram_id
    if token is None or not token.get_secret_value() or owner is None:
        log.error("Mini App: нет TELEGRAM_BOT_TOKEN или OWNER_TELEGRAM_ID")
        raise HTTPException(503, "not_configured")
    header = request.headers.get("authorization", "")
    data = header[len(SCHEME) :] if header.startswith(SCHEME) else ""
    try:
        return check_init_data(
            data,
            token.get_secret_value(),
            owner,
            clock(),
            timedelta(hours=settings.webapp_auth_max_age_hours),
        )
    except InitDataError as e:
        log.info("Mini App: вход отклонён: %s", e.reason)
        raise HTTPException(401, "unauthorized") from None


Owner = Annotated[int, Depends(require_owner)]

router = APIRouter(prefix=PREFIX, dependencies=[Depends(require_owner)])


class MeOut(BaseModel):
    user_id: int
    tz: str


@router.get("/me")
async def me(user_id: Owner, settings: SettingsDep) -> MeOut:
    return MeOut(user_id=user_id, tz=settings.timezone)


def _not_found() -> HTTPException:
    return HTTPException(404, "not_found")


# Вкладки списка — как в боте (`/promises`), плюс «все».
TABS: dict[str, list[str] | None] = {
    "mine": ["promise_mine"],
    "theirs": ["promise_theirs"],
    "wait": ["request_to_me", "question_to_me"],
    "all": None,
}
Tab = Literal["mine", "theirs", "wait", "all", "focus", "unanswered"]


@dataclass(frozen=True)
class ItemsPage:
    items: list[ItemView]
    total: int


@router.get("/items")
async def items_list(
    repo: MiniApp,
    settings: SettingsDep,
    clock: Clock,
    tab: Tab = "all",
    closed: bool = False,
    archived: bool = False,
    chat_id: int | None = None,
    person_id: int | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> ItemsPage:
    if archived and (closed or tab in ("focus", "unanswered")):
        raise HTTPException(422, "incompatible_archive_filter")
    if tab in ("focus", "unanswered"):
        if closed:
            raise HTTPException(422, "open_items_only")
        views, total = await repo.priorities(
            tab,
            clock().astimezone(ZoneInfo(settings.timezone)),
            timedelta(days=settings.focus_recent_days),
            settings.focus_due_days,
            chat_id,
            person_id,
            offset,
            limit,
        )
    else:
        views, total = await repo.items(
            TABS[tab], closed, chat_id, offset, limit, person_id, archived=archived
        )
    return ItemsPage(items=views, total=total)


@dataclass(frozen=True)
class TabCount:
    open: int
    overdue: int
    today: int


@router.get("/items/counts")
async def items_counts(
    repo: MiniApp,
    settings: SettingsDep,
    clock: Clock,
    chat_id: int | None = None,
    person_id: int | None = None,
) -> dict[str, TabCount]:
    """Счётчики открытых пунктов для вкладок: всего, просрочено, на сегодня."""
    today = clock().astimezone(ZoneInfo(settings.timezone)).date()
    by_type = await repo.open_counts(chat_id, person_id, today)
    out: dict[str, TabCount] = {}
    for tab, types in TABS.items():
        rows = [v for t, v in by_type.items() if types is None or t in types]
        out[tab] = TabCount(*(sum(r[i] for r in rows) for i in range(3)))
    return out


@router.get("/items/{item_id}")
async def item_detail(item_id: int, repo: MiniApp) -> ItemDetail:
    detail = await repo.item_detail(item_id)
    if detail is None:
        raise _not_found()
    return detail


@router.get("/chats/{chat_id}/messages")
async def chat_messages(
    chat_id: int,
    repo: MiniApp,
    anchor: int | None = None,
    direction: Direction = "before",
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> list[MessageView]:
    return await repo.messages(chat_id, anchor, direction, limit)


class ActionIn(BaseModel):
    action: Literal["done", "cancel", "wrong", "undo", "snooze", "archive"]
    snooze_days: Literal[1, 3, 7] | None = None

    @model_validator(mode="after")
    def _days_for_snooze(self) -> "ActionIn":
        if (self.action == "snooze") != (self.snooze_days is not None):
            raise ValueError("snooze_days нужен только для snooze")
        return self


@dataclass(frozen=True)
class ActionOut:
    item: ItemView
    changed: bool
    conflict: bool


@router.post("/items/{item_id}/action")
async def item_action(item_id: int, body: ActionIn, items: Items, clock: Clock) -> ActionOut:
    action = ItemAction(body.action)
    result = await items.apply(item_id, action, clock(), body.snooze_days)
    if result.view is None:
        raise _not_found()
    log.info("Mini App: пункт %s: %s, изменён=%s", item_id, action.value, result.changed)
    return ActionOut(item=result.view, changed=result.changed, conflict=result.conflict)


# Чаты — как `/chats` в боте: за 7 дней по числу сообщений, поиск по названию.
CHATS_SINCE = timedelta(days=7)


@dataclass(frozen=True)
class ChatsPage:
    chats: list[ChatView]
    total: int


@router.get("/chats")
async def chats_list(
    items: Items,
    clock: Clock,
    query: Annotated[str | None, Query(max_length=100)] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> ChatsPage:
    q = (query or "").strip() or None
    views, total = await items.chats(q, clock() - CHATS_SINCE, offset, limit)
    return ChatsPage(chats=views, total=total)


@dataclass(frozen=True)
class MemoryCard:
    text: str
    updated_at: datetime


@dataclass(frozen=True)
class ChatCard(ChatView):
    """Чат и его карточка этапа 5: чем чат был занят в последнее время."""

    memory: MemoryCard | None = None


@router.get("/chats/{chat_id}")
async def chat_card(chat_id: int, items: Items, people: People, clock: Clock) -> ChatCard:
    view = await items.chat(chat_id, clock() - CHATS_SINCE)
    if view is None:
        raise _not_found()
    kind: Literal["person", "chat"] = "person" if view.kind == "private" else "chat"
    card = await people.card(kind, chat_id)
    memory = MemoryCard(*card) if card is not None else None
    return ChatCard(**{f.name: getattr(view, f.name) for f in fields(view)}, memory=memory)


class ModeIn(BaseModel):
    mode: Literal["full", "mentions", "off"]


@router.post("/chats/{chat_id}/mode")
async def chat_mode(chat_id: int, body: ModeIn, items: Items) -> ChatView:
    try:
        view = await items.set_chat_mode(chat_id, body.mode)
    except ValueError:
        raise HTTPException(422, "mode_not_allowed") from None
    if view is None:
        raise _not_found()
    log.info("Mini App: чат %s: режим %s", chat_id, body.mode)
    return view


class SearchIn(BaseModel):
    """Поиск — POST: запрос в теле, а не в адресе, который uvicorn пишет в access-лог."""

    q: str = Field(max_length=200)
    chat_id: int | None = None
    person_id: int | None = None
    since: date | None = None
    until: date | None = None
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=30, ge=1, le=50)

    @field_validator("q")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("пустой запрос")
        return v


@dataclass(frozen=True)
class SearchOut:
    hits: list[SearchHit]
    total: int


@router.post("/search")
async def search(body: SearchIn, repo: MiniApp, settings: SettingsDep) -> SearchOut:
    tz = ZoneInfo(settings.timezone)
    since = datetime.combine(body.since, time(), tz) if body.since else None
    until = datetime.combine(body.until + timedelta(days=1), time(), tz) if body.until else None
    hits, total = await repo.search(
        body.q, body.chat_id, since, until, body.offset, body.limit, body.person_id
    )
    log.info("поиск по словам: найдено %d", total)  # и для Mini App, и для агентов
    return SearchOut(hits=hits, total=total)


@router.post("/ask")
async def ask_diane(
    body: AskIn, tools: ToolsDep, llm: LLMDep, settings: SettingsDep, clock: Clock
) -> AskOut:
    """Вопрос Дайане: агентный цикл этапа 6, ответ простым текстом с номерами источников."""
    return await ask(body.question, tools, llm, settings, clock())


@dataclass(frozen=True)
class ReportsPage:
    reports: list[ReportView]
    total: int


@router.get("/reports")
async def reports_list(
    repo: MiniApp,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> ReportsPage:
    views, total = await repo.reports(offset, limit)
    return ReportsPage(reports=views, total=total)


@router.get("/reports/{report_id}")
async def report(report_id: int, repo: MiniApp) -> ReportView:
    view = await repo.report(report_id)
    if view is None:
        raise _not_found()
    return view


# Карточка человека: график частоты за полгода по неделям.
PERSON_WEEKS = 26


@dataclass(frozen=True)
class PeoplePage:
    people: list[PersonView]
    total: int


@router.get("/people")
async def people_list(
    repo: MiniApp,
    clock: Clock,
    query: Annotated[str | None, Query(max_length=100)] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> PeoplePage:
    q = (query or "").strip() or None
    people, total = await repo.people(q, clock(), offset, limit)
    return PeoplePage(people=people, total=total)


@dataclass(frozen=True)
class Week:
    week: date
    theirs: int
    mine: int


@dataclass(frozen=True)
class Trend:
    """Динамика за 30 дней против обычного (среднее за 30 дней по прошлым 90)."""

    down: bool
    msgs_30d: int
    usual: int


def trend(st: Stats, s: Settings) -> Trend | None:
    """То же правило, что «Стали реже» в недельной сводке: пороги `WEEKLY_DROP_*`.
    «Чаще» — зеркально: больше обычного во столько же раз."""
    usual = st.msgs_prev90 / 3
    if usual <= 0 or usual < s.weekly_drop_min_prev:
        return None
    if st.msgs_30d < s.weekly_drop_ratio * usual:
        return Trend(True, st.msgs_30d, round(usual))
    if st.msgs_30d > usual / s.weekly_drop_ratio:
        return Trend(False, st.msgs_30d, round(usual))
    return None


@dataclass(frozen=True)
class PersonCard:
    person: PersonView
    weeks: list[Week]
    items: list[ItemView]
    # этап 5: None — ещё не посчитано (пересчёт раз в день, карточки — по эпизодам)
    stats: Stats | None
    card: MemoryCard | None
    trend: Trend | None = None


@router.get("/people/{person_id}")
async def person_card(
    person_id: int, repo: MiniApp, people: People, clock: Clock, settings: SettingsDep
) -> PersonCard:
    now = clock()
    person = await repo.person(person_id, now)
    if person is None:
        raise _not_found()
    weeks = await repo.person_weeks(person_id, now, ZoneInfo(settings.timezone), PERSON_WEEKS)
    # пункты с человеком: из личного чата и где он участник в группах
    items, _ = await repo.items(None, False, None, 0, 50, person.id)
    p5 = await people.person(person.chat_id)
    card = None
    if p5 is not None and p5.card_text and p5.card_updated_at is not None:
        card = MemoryCard(p5.card_text, p5.card_updated_at)
    return PersonCard(
        person=person,
        weeks=[Week(w, theirs, mine) for w, theirs, mine in weeks],
        items=items,
        stats=p5.stats if p5 is not None else None,
        card=card,
        trend=trend(p5.stats, settings) if p5 is not None and p5.stats is not None else None,
    )


class LabelIn(BaseModel):
    label: Literal["important", "ignore"] | None


@router.post("/people/{person_id}/label")
async def person_label(
    person_id: int, body: LabelIn, repo: MiniApp, people: People, clock: Clock
) -> PersonView:
    """Метка «важный» / «игнорировать» или без метки — та же, что в боте (/people)."""
    # сначала проверяем, что человек есть в Mini App: иначе метка запишется, а ответ — 404
    if await repo.person(person_id, clock()) is None:
        raise _not_found()
    if await people.set_label(person_id, body.label) is None:
        raise _not_found()
    view = await repo.person(person_id, clock())
    if view is None:
        raise _not_found()
    log.info("Mini App: метка человека %d: %s", person_id, body.label or "нет")
    return view
