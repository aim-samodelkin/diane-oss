"""Команды и кнопки бота. Логика — в репозиториях и экранах, здесь — только связка.

Тексты пунктов и итогов уходят владельцу в Telegram; в лог — только id и тип ошибки.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from html import escape
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery,
    ErrorEvent,
    InaccessibleMessage,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    MessageOriginChannel,
    MessageOriginChat,
    MessageOriginHiddenUser,
    MessageOriginUser,
    ReplyParameters,
    WebAppInfo,
)

from diane.agent.draft import (
    DraftSource,
    DraftUnavailable,
    draft_for_chat,
    draft_for_item,
    draft_for_text,
)
from diane.agent.forward import classify, fallback
from diane.agent.loop import AgentLLM, run_agent
from diane.agent.render import REASONS, answer_html, hits_html
from diane.agent.tools import ToolBox
from diane.agent.types import Draft, ForwardItem, ForwardMatch
from diane.bot.callbacks import AlertCb, ChatCb, FwdCb, ItemCb, ListCb, PersonCb, link_card
from diane.bot.screens import (
    DRAFT_TYPES,
    PAGE_SIZE,
    TABS,
    Screen,
    chat_card,
    chats_list,
    draft_keyboard,
    draft_screen,
    forward_menu,
    help_screen,
    item_card,
    items_list,
    people_list,
    person_brief,
    person_card,
    remind_menu,
    signal_card,
    signal_snooze_menu,
    snooze_menu,
    start_screen,
    who_choice,
)
from diane.config import AnalysisSettings
from diane.items import SNOOZE_DAYS, ItemAction
from diane.reports.build import ReportDeps, build_report
from diane.storage.items import ActionResult
from diane.views import Button, ChatView, ItemView, Keyboard, PersonView, SignalView

log = logging.getLogger(__name__)

OWNER_NAME = "владелец"
FORWARD_QUESTION = "Что это за сообщение, о чём речь и что от меня ждут?"
FORWARD_LATER = "Пересланные сообщения появятся вместе с поиском."
FORWARD_AGAIN = "Перешли сообщение ещё раз"
FORWARD_NOT_READY = "Сообщение ещё не разобрано, попробуй через минуту"
# «Напомнить»: через сколько часов; 0 — завтра в REMIND_MORNING по TIMEZONE.
REMIND_HOURS = (3, 0, 72, 168)
REMIND_MORNING = time(9, 0)
REMIND_NIGHT_END = time(5, 0)  # до этого часа «завтра в 9» — это сегодня утром
ALBUM_TTL = timedelta(seconds=10)  # столько помним альбом, чтобы ответить на него один раз
FORWARD_FAILED = "Не получилось, попробуй ещё раз"
# Текст пересланного в контексте агента и в запасном поиске — до стольких символов.
FORWARD_CONTEXT_CHARS = 1500
FORWARD_QUERY_CHARS = 300

CHATS_SINCE = timedelta(days=7)
_ACTIONS = {
    "done": ItemAction.DONE,
    "cancel": ItemAction.CANCEL,
    "wrong": ItemAction.WRONG,
    "undo": ItemAction.UNDO,
    "snooze": ItemAction.SNOOZE,
}
_DONE_TEXT = {
    ItemAction.DONE: "Отметила: сделано",
    ItemAction.CANCEL: "Отменила",
    ItemAction.WRONG: "Поняла, это не пункт",
    ItemAction.UNDO: "Вернула в открытые",
    ItemAction.SNOOZE: "Отложила",
}


class ItemsStore(Protocol):
    async def get(self, item_id: int) -> ItemView | None: ...

    async def apply(
        self, item_id: int, action: ItemAction, now: datetime, snooze_days: int | None = None
    ) -> ActionResult: ...

    async def page(
        self, types: list[str], offset: int, limit: int
    ) -> tuple[list[ItemView], int]: ...

    async def chats(
        self, query: str | None, since: datetime, offset: int, limit: int
    ) -> tuple[list[ChatView], int]: ...

    async def chat(self, chat_id: int, since: datetime) -> ChatView | None: ...

    async def set_chat_mode(self, chat_id: int, mode: str) -> ChatView | None: ...


class PeopleViews(Protocol):
    async def people_page(
        self, query: str | None, offset: int, limit: int
    ) -> tuple[list[PersonView], int]: ...

    async def person(self, chat_id: int) -> PersonView | None: ...

    async def set_label(self, chat_id: int, label: str | None) -> PersonView | None: ...


class SignalsStore(Protocol):
    async def view(self, alert_id: int) -> SignalView | None: ...

    async def react(
        self, alert_id: int, kind: str, now: datetime
    ) -> tuple[SignalView | None, bool]: ...


class DraftStore(DraftSource, Protocol):
    """Данные черновика: пункт, контекст чата и «плохой черновик» (feedback)."""

    async def bad_draft(self, item_id: int, now: datetime) -> bool: ...


_REACTIONS = {"up": "important", "down": "not_important"}
_REACT_TEXT = {"important": "Запомнила: важно", "not_important": "Запомнила: такое не важно"}


_LABEL_ACTIONS: dict[str, str | None] = {
    "important": "important",
    "ignore": "ignore",
    "clear": None,
}
_LABEL_TEXT = {
    "important": "Отметила: важный",
    "ignore": "Буду игнорировать",
    "clear": "Метку сняла",
}


class ForwardStore(Protocol):
    """Пересланные сообщения: поиск в переписке и пункт из них."""

    async def match_forward(
        self, sender_id: int | None, from_owner: bool, at: datetime, text: str
    ) -> ForwardMatch | None: ...

    async def forward_item_id(self, m: ForwardMatch) -> int | None: ...

    async def create_forward_item(
        self, m: ForwardMatch, fi: ForwardItem, now: datetime, remind_at: datetime | None
    ) -> int: ...


@dataclass(frozen=True)
class Forwarded:
    """Что известно о пересланном из самого Telegram. `sender_id` None — отправитель скрыт,
    это канал или группа от своего имени, или это сам владелец (`from_owner`)."""

    sender_id: int | None
    from_owner: bool
    sender_name: str
    at: datetime
    text: str


def forwarded_info(m: Message) -> Forwarded | None:
    """Отправитель, дата и текст пересланного. Пересылает всегда владелец (чужих отсекает
    `OwnerOnly`), так что своё сообщение — когда исходный автор и есть `from_user`."""
    o = m.forward_origin
    if o is None:
        return None
    text = m.text or m.caption or ""
    if isinstance(o, MessageOriginUser):
        mine = m.from_user is not None and o.sender_user.id == m.from_user.id
        if mine:
            return Forwarded(None, True, OWNER_NAME, o.date, text)
        return Forwarded(o.sender_user.id, False, o.sender_user.full_name, o.date, text)
    if isinstance(o, MessageOriginHiddenUser):
        name = o.sender_user_name
    elif isinstance(o, MessageOriginChat):
        name = o.sender_chat.title or "Группа"
    elif isinstance(o, MessageOriginChannel):
        name = o.chat.title or "Канал"
    else:
        name = "Неизвестный"
    return Forwarded(None, False, name, o.date, text)


def remind_time(hours: int, now: datetime, tz: ZoneInfo) -> datetime:
    """Когда напомнить: через `hours` часов; 0 — завтра в 9:00 по часовому поясу владельца.
    Между 00:00 и 05:00 «завтра» — это сегодня: владелец ещё не ложился."""
    if hours:
        return now + timedelta(hours=hours)
    local = now.astimezone(tz)
    day = local.date() if local.time() < REMIND_NIGHT_END else local.date() + timedelta(days=1)
    return datetime.combine(day, REMIND_MORNING, tzinfo=tz)


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def forward_context(f: Forwarded, match: ForwardMatch | None, tz: ZoneInfo) -> str:
    """Контекст для агента: что переслано и где оно в переписке (эпизод можно прочитать)."""
    lines = [
        f"владелец переслал сообщение. Автор: {_clip(f.sender_name, 100)}. "
        f"Отправлено: {f.at.astimezone(tz):%d.%m.%Y %H:%M}.",
        f"Текст: «{_clip(f.text, FORWARD_CONTEXT_CHARS)}»"
        if f.text.strip()
        else "Текста нет (медиа без подписи).",
    ]
    if match is None:
        lines.append("В сохранённой переписке этого сообщения нет.")
    elif match.episode_id is None:
        lines.append(
            f"Нашлось в чате «{_clip(match.chat_title, 100)}» (chat_id {match.chat_id}), "
            "в эпизод ещё не попало."
        )
    else:
        lines.append(
            f"Нашлось в чате «{_clip(match.chat_title, 100)}» (chat_id {match.chat_id}), "
            f"эпизод {match.episode_id} — его можно прочитать инструментом episode."
        )
    return "\n".join(lines)


class ReportsStore(Protocol):
    async def last_end(self, kind: str = "daily") -> datetime | None: ...

    async def save(
        self,
        kind: str,
        start: datetime,
        end: datetime,
        text: str,
        item_ids: list[int],
        model: str | None,
        cost: Any,
    ) -> int: ...


StatusScreen = Callable[[datetime], Awaitable[Screen]]


@dataclass
class BotDeps:
    items: ItemsStore
    reports: ReportsStore
    report_deps: ReportDeps
    tz: ZoneInfo
    clock: Callable[[], datetime]
    status: StatusScreen | None = None
    people: PeopleViews | None = None
    # вопросы Дайане и /who; без них текст — подсказка, /who — «появится позже»
    tools: ToolBox | None = None
    llm: AgentLLM | None = None
    settings: AnalysisSettings | None = None
    signals: SignalsStore | None = None
    # «Подготовь ответ»: нужны ещё tools, llm и settings
    drafts: DraftStore | None = None
    # Адрес Mini App: кнопка «Контекст» у карточки. None — кнопки нет.
    webapp_url: str | None = None
    # пересланные сообщения: нужны ещё tools, llm, settings и drafts
    forwards: ForwardStore | None = None


def _button(b: Button) -> InlineKeyboardButton:
    if b.web_app:
        return InlineKeyboardButton(text=b.text, web_app=WebAppInfo(url=b.web_app))
    return InlineKeyboardButton(text=b.text, callback_data=b.data)


def markup(kb: Keyboard) -> InlineKeyboardMarkup | None:
    if not kb:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[_button(b) for b in row] for row in kb])


async def _send(message: Message, screen: Screen) -> Message:
    return await message.answer(screen.text, reply_markup=markup(screen.keyboard))


async def _edit(message: Message, screen: Screen) -> None:
    try:
        await message.edit_text(screen.text, reply_markup=markup(screen.keyboard))
    except TelegramBadRequest as e:
        if "not modified" not in e.message:
            raise


def _message(cb: CallbackQuery) -> Message | None:
    m = cb.message
    return None if m is None or isinstance(m, InaccessibleMessage) else m


async def _show_in_card(listing: Message, screen: Screen, card_id: int) -> None:
    """Пункт — в карточку под списком. Карточки нет или её удалили — новая, и номера
    списка теперь ведут в неё."""
    if card_id:
        try:
            await listing.bot.edit_message_text(  # type: ignore[union-attr]
                screen.text,
                chat_id=listing.chat.id,
                message_id=card_id,
                reply_markup=markup(screen.keyboard),
            )
            return
        except TelegramBadRequest as e:
            if "not modified" in e.message:
                return
            log.info("карточка %s недоступна, присылаю новую", card_id)
    card = await _send(listing, screen)
    if listing.reply_markup is None:
        return
    relinked = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                b.model_copy(update={"callback_data": link_card(b.callback_data, card.message_id)})
                if b.callback_data
                else b
                for b in row
            ]
            for row in listing.reply_markup.inline_keyboard
        ]
    )
    try:
        await listing.edit_reply_markup(reply_markup=relinked)
    except TelegramBadRequest as e:
        log.info("номера списка не перепривязаны: %s", type(e).__name__)


def build_router(deps: BotDeps) -> Router:
    router = Router(name="diane")
    drafting: set[int] = set()  # пункты, у которых черновик готовится прямо сейчас
    # (действие, id пересланного): пункт, черновик или контекст готовится прямо сейчас
    forwarding: set[tuple[str, int]] = set()
    albums: dict[str, datetime] = {}  # media_group_id -> когда увидели первое сообщение

    def _today() -> date:
        """Сегодня по часовому поясу владельца: от него считаются подписи сроков."""
        return deps.clock().astimezone(deps.tz).date()

    def _forward_ready() -> bool:
        return None not in (deps.forwards, deps.tools, deps.llm, deps.settings, deps.drafts)

    # Пересланное — не вопрос и не команда (даже если начинается с «/»): ищем в переписке и
    # предлагаем, что с ним сделать. Поэтому хендлер — первым.
    @router.message(F.forward_origin)
    async def forward(message: Message) -> None:
        gid = message.media_group_id
        if gid is not None:
            # альбом приходит пачкой сообщений: отвечаем на первое, остальные пропускаем
            now = deps.clock()
            for k in [k for k, t in albums.items() if now - t > ALBUM_TTL]:
                del albums[k]
            if gid in albums:
                return
            albums[gid] = now
        info = forwarded_info(message)
        if info is None or not _forward_ready():
            await message.answer(FORWARD_LATER)
            return
        assert deps.forwards is not None  # noqa: S101 — проверено в _forward_ready
        try:
            match = await deps.forwards.match_forward(
                info.sender_id, info.from_owner, info.at, info.text
            )
        except Exception as e:
            log.error("пересылка: поиск не удался: %s", type(e).__name__)
            await message.answer(FORWARD_FAILED)
            return
        log.info(
            "пересылка: найдено=%s, чат %s, эпизод %s",
            match is not None,
            match.chat_id if match else None,
            match.episode_id if match else None,
        )
        screen = forward_menu(match, deps.tz)
        await message.answer(
            screen.text,
            reply_markup=markup(screen.keyboard),
            reply_parameters=ReplyParameters(
                message_id=message.message_id, allow_sending_without_reply=True
            ),
        )

    @router.message(CommandStart())
    async def start(message: Message) -> None:
        await _send(message, start_screen())

    @router.message(Command("today"))
    async def today(message: Message) -> None:
        placeholder = await message.answer("Собираю…")
        now = deps.clock()
        try:
            start_at = await deps.reports.last_end("daily") or now - timedelta(hours=24)
            built = await build_report("today", start_at, now, deps.report_deps)
            r = built.rendered
            await deps.reports.save(
                "today", start_at, now, r.text, r.item_ids, built.model, built.cost
            )
        except Exception as e:
            log.error("/today не собран: %s", type(e).__name__)
            await _edit(placeholder, Screen("Не получилось собрать итог. Попробуй позже.", []))
            return
        await _edit(placeholder, Screen(r.text, r.keyboard))
        log.info("/today: пунктов %d, эпизодов %d", len(r.item_ids), built.episodes)

    @router.message(Command("promises"))
    async def promises(message: Message) -> None:
        await _send(message, await _list_screen("mine", 0))

    @router.message(Command("chats"))
    async def chats(message: Message, command: CommandObject) -> None:
        query = (command.args or "").strip() or None
        await _send(message, await _chats_screen(query, 0))

    @router.message(Command("status"))
    async def status(message: Message) -> None:
        if deps.status is None:
            await message.answer("Статус появится вместе с оповещениями.")
            return
        await _send(message, await deps.status(deps.clock()))

    @router.message(Command("people"))
    async def people(message: Message, command: CommandObject) -> None:
        if deps.people is None:
            await message.answer("Люди появятся вместе со статистикой.")
            return
        query = (command.args or "").strip() or None
        await _send(message, await _people_screen(query, 0))

    @router.message(Command("who"))
    async def who(message: Message, command: CommandObject) -> None:
        name = (command.args or "").strip()
        if not name:
            await message.answer("Напиши имя: /who Петя")
            return
        if deps.tools is None:
            await message.answer("Справка появится вместе с поиском.")
            return
        people = await deps.tools.find_people(name)
        log.info("/who: найдено людей %d", len(people))
        if not people:
            await message.answer(f"Не нашла никого по «{escape(name[:60])}».")
            return
        if len(people) > 1:
            await _send(message, who_choice(people, name))
            return
        brief = await deps.tools.person_brief(people[0].id)
        if brief is None:
            await message.answer("Не нашла справку по этому человеку.")
            return
        await _send(message, person_brief(brief, deps.clock(), deps.tz))

    @router.message(F.text, ~F.text.startswith("/"), F.forward_origin.is_(None))
    async def question(message: Message) -> None:
        if deps.tools is None or deps.settings is None:
            await _send(message, help_screen())
            return
        placeholder = await message.answer("Ищу…")
        await _answer_into(placeholder, deps.tools, deps.settings, (message.text or "").strip())

    async def _answer_into(
        placeholder: Message,
        tools: ToolBox,
        s: AnalysisSettings,
        text: str,
        context: str | None = None,
        query: str | None = None,
    ) -> None:
        try:
            html = await _answer(tools, s, text, context, query)
        except Exception as e:
            log.error("вопрос без ответа: %s", type(e).__name__)
            await _edit(placeholder, Screen("Не получилось ответить. Попробуй позже.", []))
            return
        await _edit(placeholder, Screen(html, []))

    async def _answer(
        tools: ToolBox,
        s: AnalysisSettings,
        text: str,
        context: str | None = None,
        query: str | None = None,
    ) -> str:
        """Ответ агента; без модели (бюджет, нет ключа, сбой) — найденные по `query` (по
        умолчанию — по самому вопросу) места."""
        stop = "unavailable"
        if deps.llm is not None:
            a = await run_agent(text, tools, deps.llm, s, deps.clock(), context)
            if a.stop == "answer":
                return answer_html(a, deps.tz)
            stop = a.stop
        q = text if query is None else query
        hits = (await tools.search(q)).hits if q.strip() else []
        log.info("вопрос: запасной ответ (%s), мест %d", stop, len(hits))
        return hits_html(hits, deps.tz, REASONS[stop])

    @router.message(F.text)
    async def other(message: Message) -> None:
        await _send(message, help_screen())

    async def _list_screen(tab: str, page: int, card: int = 0) -> Screen:
        _, types = TABS[tab]
        views, total = await deps.items.page(types, page * PAGE_SIZE, PAGE_SIZE)
        return items_list(tab, views, total, page, card, today=_today())

    async def _chats_screen(query: str | None, page: int) -> Screen:
        since = deps.clock() - CHATS_SINCE
        views, total = await deps.items.chats(query, since, page * PAGE_SIZE, PAGE_SIZE)
        return chats_list(views, total, page, query)

    async def _people_screen(query: str | None, page: int) -> Screen:
        if deps.people is None:
            return Screen("Люди появятся вместе со статистикой.", [])
        views, total = await deps.people.people_page(query, page * PAGE_SIZE, PAGE_SIZE)
        return people_list(views, total, page, query, deps.clock(), deps.tz)

    @router.callback_query(PersonCb.filter())
    async def person_button(cb: CallbackQuery, callback_data: PersonCb) -> None:
        msg = _message(cb)
        page = max(callback_data.page, 0)
        if callback_data.a == "brief":
            if deps.tools is None:
                await cb.answer("Справка появится вместе с поиском.")
                return
            brief = await deps.tools.person_brief(callback_data.id)
            await cb.answer(None if brief is not None else "Человек не найден")
            if brief is not None and msg is not None:
                await _edit(msg, person_brief(brief, deps.clock(), deps.tz, page))
            return
        if deps.people is None:
            await cb.answer()
            return
        if callback_data.a == "list":
            await cb.answer()
            if msg is not None:
                await _edit(msg, await _people_screen(None, page))
            return
        if callback_data.a in _LABEL_ACTIONS:
            view = await deps.people.set_label(callback_data.id, _LABEL_ACTIONS[callback_data.a])
            text = _LABEL_TEXT[callback_data.a] if view is not None else "Человек не найден"
            await cb.answer(text)
            log.info("человек %s: метка %s", callback_data.id, callback_data.a)
        else:  # show
            view = await deps.people.person(callback_data.id)
            await cb.answer(None if view is not None else "Человек не найден")
        if view is not None and msg is not None:
            await _edit(msg, person_card(view, deps.clock(), deps.tz, page))

    @router.callback_query(ItemCb.filter())
    async def item_button(cb: CallbackQuery, callback_data: ItemCb) -> None:
        # на кнопку отвечаем до правки сообщения: упадёт правка — индикатор не зависнет
        msg = _message(cb)
        a = callback_data.a
        if a in ("draft", "bad"):
            await _draft_button(cb, msg, callback_data)
            return
        if a in ("show", "snz", "back"):
            view = await deps.items.get(callback_data.id)
            await cb.answer(None if view is not None else "Пункт не найден")
            if view is None or msg is None:
                return
            if a == "show":
                await _show_in_card(
                    msg, item_card(view, deps.tz, _today(), deps.webapp_url), callback_data.d
                )
            else:
                today = _today()
                screen = (
                    snooze_menu(view, deps.tz, today)
                    if a == "snz"
                    else item_card(view, deps.tz, today, deps.webapp_url)
                )
                await _edit(msg, screen)
            return
        action = _ACTIONS.get(a)
        if action is None or (action is ItemAction.SNOOZE and callback_data.d not in SNOOZE_DAYS):
            await cb.answer()
            return
        days = callback_data.d if action is ItemAction.SNOOZE else None
        res = await deps.items.apply(callback_data.id, action, deps.clock(), days)
        if res.view is None:
            await cb.answer("Пункт не найден")
            return
        if res.conflict:
            await cb.answer("Уже есть такой открытый пункт", show_alert=True)
        elif res.changed:
            await cb.answer(_DONE_TEXT[action])
        else:
            await cb.answer("Уже отмечено")
        log.info("пункт %s: %s, изменён=%s", callback_data.id, action.value, res.changed)
        if msg is not None:
            await _edit(msg, item_card(res.view, deps.tz, _today(), deps.webapp_url))

    async def _draft_button(cb: CallbackQuery, msg: Message | None, data: ItemCb) -> None:
        """«Подготовь ответ» / «Ещё вариант» — черновик новым сообщением; «Плохой черновик» —
        feedback. Черновик уходит только в чат владельца: это ответ на его кнопку."""
        if deps.drafts is None or deps.tools is None or deps.llm is None or deps.settings is None:
            await cb.answer("Черновики появятся вместе с поиском.")
            return
        if data.a == "bad":
            ok = await deps.drafts.bad_draft(data.id, deps.clock())
            await cb.answer("Учту" if ok else "Пункт не найден")
            log.info("черновик: пункт %s, плохой, записан=%s", data.id, ok)
            return
        view = await deps.items.get(data.id)
        if view is None:
            await cb.answer("Пункт не найден")
            return
        if view.type not in DRAFT_TYPES or view.status not in ("open", "snoozed"):
            await cb.answer("Ответ нужен только на открытую просьбу или вопрос")
            return
        if data.id in drafting:
            await cb.answer("Уже готовлю")
            return
        await cb.answer()
        if msg is None:
            return
        drafting.add(data.id)
        try:
            await _make_draft_message(msg, view.chat_title, data.id)
        finally:
            drafting.discard(data.id)

    async def _make_draft_message(msg: Message, chat_title: str, item_id: int) -> None:
        assert deps.drafts and deps.tools and deps.llm and deps.settings  # noqa: S101
        placeholder = await msg.answer("Готовлю черновик…")
        try:
            draft = await draft_for_item(item_id, deps.tools, deps.drafts, deps.llm, deps.settings)
        except DraftUnavailable as e:
            log.info("черновик: пункт %s, без модели (%s)", item_id, e.kind)
            reason = REASONS[e.kind]
            await _edit(placeholder, Screen(f"Не получилось подготовить черновик: {reason}", []))
            return
        except Exception as e:
            log.error("черновик: пункт %s не собран: %s", item_id, type(e).__name__)
            await _edit(
                placeholder, Screen("Не получилось подготовить черновик. Попробуй позже.", [])
            )
            return
        await _edit(placeholder, draft_screen(chat_title, draft, draft_keyboard(item_id)))

    @router.callback_query(FwdCb.filter())
    async def forward_button(cb: CallbackQuery, callback_data: FwdCb) -> None:
        """Кнопки под ответом на пересланное. Исходное — то, на что отвечает сообщение с
        кнопкой; его нет (бот перезапущен, сообщение удалено) — просим переслать снова."""
        msg = _message(cb)
        orig = msg.reply_to_message if msg is not None else None
        info = forwarded_info(orig) if orig is not None else None
        if msg is None or orig is None or info is None:
            await cb.answer(FORWARD_AGAIN)
            return
        if not _forward_ready():
            await cb.answer(FORWARD_LATER)
            return
        assert deps.forwards is not None  # noqa: S101 — проверено в _forward_ready
        a = callback_data.a
        if a not in ("item", "remind", "rem", "back", "draft", "ctx") or (
            a == "rem" and callback_data.h not in REMIND_HOURS
        ):
            await cb.answer()
            return
        try:
            match = await deps.forwards.match_forward(
                info.sender_id, info.from_owner, info.at, info.text
            )
        except Exception as e:
            log.error("пересылка: поиск не удался: %s", type(e).__name__)
            await cb.answer(FORWARD_FAILED)
            return
        if a == "back":
            await cb.answer()
            await _edit(msg, forward_menu(match, deps.tz))
            return
        if a in ("item", "remind", "rem"):
            if match is None:
                await cb.answer("Не нашла это сообщение в переписке")
                return
            if match.episode_id is None:
                await cb.answer(FORWARD_NOT_READY)
                return
            if a == "remind":
                await cb.answer()
                await _edit(msg, remind_menu(match, deps.tz))
                return
        if a == "draft" and not info.text.strip():
            await cb.answer("В сообщении нет текста")
            return
        key = ("item" if a == "rem" else a, orig.message_id)
        if key in forwarding:
            await cb.answer("Уже готовлю")
            return
        await cb.answer()
        reply = ReplyParameters(message_id=orig.message_id, allow_sending_without_reply=True)
        forwarding.add(key)
        try:
            if a == "draft":
                await _forward_draft(msg, reply, info, match)
            elif a == "ctx":
                placeholder = await msg.answer("Ищу…", reply_parameters=reply)
                assert deps.tools and deps.settings  # noqa: S101
                await _answer_into(
                    placeholder,
                    deps.tools,
                    deps.settings,
                    FORWARD_QUESTION,
                    forward_context(info, match, deps.tz),
                    _clip(info.text, FORWARD_QUERY_CHARS),
                )
            else:
                assert match is not None  # noqa: S101 — проверено выше
                hours = callback_data.h if a == "rem" else None
                await _forward_item(msg, reply, info, match, hours)
        finally:
            forwarding.discard(key)

    async def _forward_item(
        msg: Message,
        reply: ReplyParameters,
        info: Forwarded,
        match: ForwardMatch,
        hours: int | None,
    ) -> None:
        """Пункт из пересланного (или уже заведённый) — карточкой в ответ на исходное. С
        `hours` — ещё и напоминание; меню под пересланным возвращается к началу."""
        assert deps.forwards and deps.llm and deps.settings  # noqa: S101
        now = deps.clock()
        remind_at = None if hours is None else remind_time(hours, now, deps.tz)
        try:
            existing = await deps.forwards.forward_item_id(match)
            fi = (
                fallback(info.text, match.is_outgoing, info.sender_name)
                if existing is not None
                else await classify(
                    info.text,
                    match.is_outgoing,
                    info.sender_name,
                    _today(),
                    deps.llm,
                    deps.settings,
                )
            )
            item_id = await deps.forwards.create_forward_item(match, fi, now, remind_at)
            view = await deps.items.get(item_id)
        except Exception as e:
            log.error("пересылка: пункт не сделан: %s", type(e).__name__)
            await msg.answer("Не получилось сделать пункт. Попробуй позже.", reply_parameters=reply)
            return
        log.info("пересылка: пункт %s, новый=%s, напоминание=%s", item_id, existing is None, hours)
        if view is None:
            await msg.answer("Пункт не найден", reply_parameters=reply)
            return
        card = item_card(view, deps.tz, _today(), deps.webapp_url)
        text = card.text
        if remind_at is not None:
            when = remind_at.astimezone(deps.tz)
            text = f"Напомню {when:%d.%m} в {when:%H:%M}.\n\n{text}"
        await msg.answer(text, reply_markup=markup(card.keyboard), reply_parameters=reply)
        if remind_at is not None:
            await _edit(msg, forward_menu(match, deps.tz))

    async def _forward_draft(
        msg: Message, reply: ReplyParameters, info: Forwarded, match: ForwardMatch | None
    ) -> None:
        """Черновик ответа на пересланное: нашлось — с историей чата, нет — только по тексту
        и имени. «Ещё вариант» — та же кнопка: черновик тоже ответ на исходное."""
        assert deps.drafts and deps.tools and deps.llm and deps.settings  # noqa: S101
        placeholder = await msg.answer("Готовлю черновик…", reply_parameters=reply)
        title = match.chat_title if match is not None else info.sender_name
        try:
            draft: Draft
            if match is not None:
                draft = await draft_for_chat(
                    match.chat_id,
                    info.text,
                    match.at,
                    deps.tools,
                    deps.drafts,
                    deps.llm,
                    deps.settings,
                    match.episode_id,
                )
            else:
                draft = await draft_for_text(info.text, info.sender_name, deps.llm, deps.settings)
        except DraftUnavailable as e:
            log.info("черновик: пересылка, без модели (%s)", e.kind)
            reason = REASONS[e.kind]
            await _edit(placeholder, Screen(f"Не получилось подготовить черновик: {reason}", []))
            return
        except Exception as e:
            log.error("черновик: пересылка, не собран: %s", type(e).__name__)
            await _edit(
                placeholder, Screen("Не получилось подготовить черновик. Попробуй позже.", [])
            )
            return
        log.info("черновик: пересылка, найдено=%s, $%.4f", match is not None, draft.cost)
        again = [[Button("Ещё вариант", FwdCb(a="draft").pack())]]
        await _edit(placeholder, draft_screen(title, draft, again))

    @router.callback_query(AlertCb.filter())
    async def signal_button(cb: CallbackQuery, callback_data: AlertCb) -> None:
        """Кнопки сигнала: действия с главным пунктом и «Важно» / «Не важно»."""
        msg = _message(cb)
        a, alert_id = callback_data.a, callback_data.id
        if deps.signals is None:
            await cb.answer()
            return
        if a in _REACTIONS:
            view, changed = await deps.signals.react(alert_id, _REACTIONS[a], deps.clock())
            if view is None:
                await cb.answer("Сигнал не найден")
                return
            await cb.answer(_REACT_TEXT[_REACTIONS[a]] if changed else "Уже отмечено")
            log.info("сигнал %s: %s, изменён=%s", alert_id, _REACTIONS[a], changed)
        else:
            view = await deps.signals.view(alert_id)
            action = _ACTIONS.get(a)
            bad_snooze = action is ItemAction.SNOOZE and callback_data.d not in SNOOZE_DAYS
            if view is None:
                await cb.answer("Сигнал не найден")
                return
            if a in ("snz", "back"):
                await cb.answer()
                if msg is not None:
                    screen = (
                        signal_snooze_menu(view, deps.tz, _today())
                        if a == "snz"
                        else signal_card(view, deps.tz, _today(), deps.webapp_url)
                    )
                    await _edit(msg, screen)
                return
            if action is None or bad_snooze or not view.items:
                await cb.answer()
                return
            item_id = view.items[0].id
            days = callback_data.d if action is ItemAction.SNOOZE else None
            res = await deps.items.apply(item_id, action, deps.clock(), days)
            if res.conflict:
                await cb.answer("Уже есть такой открытый пункт", show_alert=True)
            elif res.changed:
                await cb.answer(_DONE_TEXT[action])
            else:
                await cb.answer("Уже отмечено" if res.view is not None else "Пункт не найден")
            log.info(
                "сигнал %s, пункт %s: %s, изменён=%s", alert_id, item_id, action.value, res.changed
            )
            view = await deps.signals.view(alert_id)
        if view is not None and msg is not None:
            await _edit(msg, signal_card(view, deps.tz, _today(), deps.webapp_url))

    @router.callback_query(ListCb.filter())
    async def list_page(cb: CallbackQuery, callback_data: ListCb) -> None:
        msg = _message(cb)
        await cb.answer()
        if callback_data.tab in TABS and callback_data.page >= 0 and msg is not None:
            screen = await _list_screen(callback_data.tab, callback_data.page, callback_data.c)
            await _edit(msg, screen)

    @router.callback_query(ChatCb.filter())
    async def chat_button(cb: CallbackQuery, callback_data: ChatCb) -> None:
        msg = _message(cb)
        page = max(callback_data.page, 0)
        if callback_data.a == "list":
            await cb.answer()
            if msg is not None:
                await _edit(msg, await _chats_screen(None, page))
            return
        if callback_data.a in ("full", "mentions", "off"):
            try:
                view = await deps.items.set_chat_mode(callback_data.id, callback_data.a)
            except ValueError:
                await cb.answer("У личного чата нет такого режима")
                return
            log.info("чат %s: режим %s", callback_data.id, callback_data.a)
        else:  # show
            view = await deps.items.chat(callback_data.id, deps.clock() - CHATS_SINCE)
        await cb.answer(None if view is not None else "Чат не найден")
        if view is not None and msg is not None:
            await _edit(msg, chat_card(view, page))

    return router


async def on_error(event: ErrorEvent) -> bool:
    """Ошибка хендлера: в лог только тип (в тексте бывают параметры запроса к базе)."""
    log.error("ошибка в хендлере: %s", type(event.exception).__name__)
    return True
