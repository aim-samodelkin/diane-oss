"""Пункт из пересланного сообщения: тип, текст и срок даёт модель, без неё — простое правило.

Один вызов модели (`task="forward_item"`, модель `LLM_MODEL_AGENT`, приоритет `USER`), ответ
`{type, text, due, due_text}` по строгой схеме. Не по схеме — один повтор. Бюджет, нет ключа,
сеть или два ответа не по схеме — запасной вариант без модели: своё сообщение — «Я обещал»,
чужое — «Просят меня», текст — начало сообщения. В лог — только тип ошибки и цена: ни текста
сообщения, ни пункта.

Без базы и без поиска: этот модуль берут evals на сервере, где может не быть fastembed.
"""

import logging
from datetime import date
from decimal import Decimal
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from diane.agent.types import OWNER_AUTHOR, ForwardItem
from diane.config import AnalysisSettings
from diane.llm.types import BudgetExceeded, LLMError, LLMRequest, LLMResult, Priority, is_systemic
from diane.processing.rules import parse_due
from diane.processing.schema import DUE_TEXT_MAX, ItemType, strict_schema

log = logging.getLogger(__name__)

TASK = "forward_item"
PROMPT_FILE = "forward_item.md"
MAX_TOKENS = 300
TEMPERATURE = 0.2
ATTEMPTS = 2
TEXT_MAX = 200
FALLBACK_CHARS = 200
# Текст сообщения в запросе — до стольких символов.
MESSAGE_CHARS = 2000
WEEKDAYS = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")

Reason = Literal["budget", "unavailable", "error"]


class ForwardLLM(Protocol):
    """Модель с бюджетом: `BudgetedLLM` или обёртка клиента в evals."""

    async def complete(self, req: LLMRequest, priority: Priority) -> LLMResult: ...


class ForwardItemOut(BaseModel):
    """Ответ модели: как пункт разбора (`ItemOut`), но без `person`, `source`, `same_as`."""

    model_config = ConfigDict(extra="forbid")

    type: ItemType
    text: str
    due: str | None
    due_text: str | None

    @field_validator("text")
    @classmethod
    def _cut_text(cls, v: str) -> str:
        return _clip(v, TEXT_MAX)

    @field_validator("due_text")
    @classmethod
    def _cut_due_text(cls, v: str | None) -> str | None:
        return None if v is None or not v.strip() else _clip(v, DUE_TEXT_MAX)


class ForwardUnavailable(Exception):
    """Модель не дала пункт. `kind`: budget, unavailable (нет ключа, сеть, деньги, 5xx),
    error (не по схеме или ошибка запроса и после повтора)."""

    def __init__(self, kind: Reason) -> None:
        super().__init__(kind)
        self.kind: Reason = kind


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def render_input(text: str, is_outgoing: bool, sender: str, today: date) -> str:
    author = OWNER_AUTHOR if is_outgoing else _clip(sender, 100)
    return "\n".join(
        [
            f"Сегодня: {WEEKDAYS[today.weekday()]}, {today:%d.%m.%Y}.",
            f"Автор: {author}",
            "",
            "Сообщение:",
            text.strip()[:MESSAGE_CHARS],
        ]
    )


def build_request(
    text: str, is_outgoing: bool, sender: str, today: date, s: AnalysisSettings
) -> LLMRequest:
    """Запрос пункта. Один для бота и evals."""
    return LLMRequest(
        task=TASK,
        model=s.llm_model_agent,
        system=(s.prompts_dir / PROMPT_FILE).read_text(encoding="utf-8"),
        user=render_input(text, is_outgoing, sender, today),
        schema_name=TASK,
        schema=strict_schema(ForwardItemOut),
        max_tokens=MAX_TOKENS,
        temperature=TEMPERATURE,
        reasoning=False,
    )


def fallback(text: str, is_outgoing: bool, sender: str) -> ForwardItem:
    """Пункт без модели: своё — «Я обещал», чужое — «Просят меня», текст — начало сообщения."""
    kind = "promise_mine" if is_outgoing else "request_to_me"
    short = _clip(text, FALLBACK_CHARS)
    if not short:
        short = "Пересланное сообщение" if is_outgoing else f"Пересланное сообщение от {sender}"
    return ForwardItem(kind, _clip(short, FALLBACK_CHARS), None, None)


async def ask_model(
    text: str, is_outgoing: bool, sender: str, today: date, llm: ForwardLLM, s: AnalysisSettings
) -> ForwardItem:
    """Пункт от модели или `ForwardUnavailable`. Цена — сумма обеих попыток."""
    req = build_request(text, is_outgoing, sender, today, s)
    cost = Decimal(0)
    for attempt in range(1, ATTEMPTS + 1):
        try:
            res = await llm.complete(req, Priority.USER)
        except BudgetExceeded:
            raise ForwardUnavailable("budget") from None
        except LLMError as e:
            cost += e.cost_usd
            if e.kind == "no_key" or is_systemic(e.kind):
                log.warning("пересылка: модель недоступна: %s", e.kind)
                raise ForwardUnavailable("unavailable") from None
            log.warning("пересылка: ошибка модели %s, попытка %d", e.kind, attempt)
            continue
        cost += res.cost_usd
        try:
            out = ForwardItemOut.model_validate_json(res.content)
        except ValidationError as e:
            log.warning(
                "пересылка: ответ не по схеме (ошибок: %d), попытка %d", e.error_count(), attempt
            )
            continue
        if not out.text:
            log.warning("пересылка: пустой текст пункта, попытка %d", attempt)
            continue
        return ForwardItem(out.type, out.text, parse_due(out.due), out.due_text, cost)
    raise ForwardUnavailable("error")


async def classify(
    text: str, is_outgoing: bool, sender: str, today: date, llm: ForwardLLM, s: AnalysisSettings
) -> ForwardItem:
    """Пункт из пересланного сообщения: от модели, а без неё — `fallback`. Пустой текст
    (медиа без подписи) — сразу `fallback`."""
    if not text.strip():
        return fallback(text, is_outgoing, sender)
    try:
        fi = await ask_model(text, is_outgoing, sender, today, llm, s)
    except ForwardUnavailable as e:
        log.info("пересылка: пункт без модели (%s)", e.kind)
        return fallback(text, is_outgoing, sender)
    log.info("пересылка: пункт %s, срок %s, $%.4f", fi.type, fi.due_date is not None, fi.cost)
    return fi
