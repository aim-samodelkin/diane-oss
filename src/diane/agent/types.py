"""Что инструменты агента отдают модели, боту и API. Без базы и без Telegram."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from diane.people.stats import Stats
from diane.search.hybrid import Hit

OWNER_AUTHOR = "Владелец"


@dataclass(frozen=True)
class EpisodeLine:
    message_id: int
    at: datetime
    who: str  # OWNER_AUTHOR для исходящих
    text: str  # медиа без текста — «[photo]»
    link: str | None  # только у супергрупп


@dataclass(frozen=True)
class EpisodeDetail:
    id: int
    chat_id: int
    chat_title: str
    chat_kind: str
    start_at: datetime
    end_at: datetime
    summary: str | None
    messages: list[EpisodeLine]  # последние живые сообщения, по порядку


@dataclass(frozen=True)
class PersonRef:
    id: int  # Telegram user id = id личного чата
    name: str
    username: str | None
    important: bool
    last_contact_at: datetime | None


@dataclass(frozen=True)
class ItemRef:
    id: int
    type: str
    text: str
    status: str  # open | snoozed
    chat_title: str
    due_date: date | None
    seen_at: datetime  # конец эпизода, где нашёлся пункт


@dataclass(frozen=True)
class PersonBrief:
    person: PersonRef
    card_text: str | None  # карточка памяти
    stats: Stats | None  # статистика личного чата
    open_items: list[ItemRef]
    recent: list[Hit]  # последние эпизоды с человеком, новые первыми


StopReason = Literal["answer", "steps", "budget", "unavailable", "error"]


@dataclass(frozen=True)
class Source:
    """Место в переписке, на которое сослался ответ агента: метка `S3` из результатов
    инструментов. `link` — только у супергрупп, иначе в ответе цитата с датой и чатом.
    У человека из `find_people` цитаты нет."""

    ref: str
    chat_title: str
    chat_kind: str
    at: datetime
    link: str | None
    quote: str
    episode_id: int | None = None


@dataclass(frozen=True)
class AgentAnswer:
    """Ответ агента. `text` — с метками `[S…]`; `sources` — только реально найденные
    места, на которые сослалась модель. `steps` — вызовы модели (без повторов),
    `episodes` — разных эпизодов в результатах инструментов. `stop`: answer — модель
    ответила; steps — не ответила за AGENT_MAX_STEPS; budget — бюджет исчерпан;
    unavailable — модель недоступна (нет ключа, сеть, деньги); error — ответ не по схеме."""

    text: str
    sources: list[Source]
    steps: int
    cost: Decimal
    episodes: int
    stop: StopReason


@dataclass(frozen=True)
class ItemTarget:
    """Пункт, на который готовим ответ: где он и чем кончился его эпизод."""

    id: int
    type: str
    text: str
    status: str
    chat_id: int
    episode_id: int
    episode_end_at: datetime


@dataclass(frozen=True)
class DraftContext:
    """Всё, что репозиторий знает о чате для черновика. `person_name` — собеседник личного
    чата, у группы None. `style` — тексты исходящих сообщений владельца в этом чате, старые
    первыми. `messages` — последние сообщения чата по порядку."""

    chat_title: str
    chat_kind: str
    person_name: str | None
    messages: list[EpisodeLine]
    card_text: str | None
    style: list[str]


@dataclass(frozen=True)
class Draft:
    """Черновик ответа владельцу: текст, заметка (что проверить или дописать; может быть пустой)
    и цена вызова модели."""

    text: str
    note: str
    cost: Decimal


@dataclass(frozen=True)
class ForwardMatch:
    """Пересланное владельцем сообщение, найденное в сохранённой переписке. `episode_id` None —
    сообщение ещё не попало в эпизод (не разобрано). `at` — дата сообщения в базе."""

    chat_id: int
    message_id: int
    episode_id: int | None
    chat_title: str
    chat_kind: str
    is_outgoing: bool
    at: datetime


@dataclass(frozen=True)
class ForwardItem:
    """Пункт из пересланного сообщения: тип, текст, срок. `cost` — цена вызова модели
    (0 — пункт собран без модели)."""

    type: str
    text: str
    due_date: date | None
    due_text: str | None
    cost: Decimal = Decimal(0)
